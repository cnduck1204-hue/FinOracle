import asyncio
import json
import logging
import re
import time
import traceback
import unicodedata
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, aclosing
from typing import cast, get_args
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import SYSTEM_PROMPT, ChatContext, history_hints
from app.agent.delivery import (
    TurnEvidence,
    deliver,
    pending_ui_card_kind,
    split_draft_stream,
    truncated_delivery,
)
from app.agent.tools import (
    TOOL_DEFINITIONS,
    ChatTools,
    parse_tool_arguments,
    tool_summary,
    tool_target,
)
from app.agent.turn_trace import (
    capture_searches,
    citation_map,
    safe_args,
    safe_text,
    visible_sources,
)
from app.agent.verified_lookup import verified_lookup
from app.core.config import ChatSettings
from app.core.exceptions import AppException
from app.rag.pipelines import PipelineRegistry
from app.repositories.documents import DocumentVersionRepository
from app.schemas.chat import (
    ChatAnswerDelta,
    ChatCardPlaceholder,
    ChatModelStep,
    ChatParagraph,
    ChatProgress,
    ChatRequest,
    ChatResponse,
    ChatToolName,
    ChatToolStep,
    ChatTurn,
)
from app.services.chat_attachments import (
    StoredChatAttachment,
    format_attachments_for_prompt,
)
from app.services.chat_sessions import StartedTurn

logger = logging.getLogger(__name__)
_ADMISSION_ATTEMPTS = 6
MAX_MODEL_CALLS = 8
PUBLIC_TOOLS = frozenset(get_args(ChatToolName))
ChatUpdate = (
    ChatProgress
    | ChatModelStep
    | ChatToolStep
    | ChatAnswerDelta
    | ChatCardPlaceholder
    | ChatParagraph
    | ChatResponse
)


# Route the current question only: cited text, attachments and past turns are not instructions.
_EXPOSURE = re.compile(
    r"\d+(?:\.\d+)?(?:%|个百分点|亿|万|元|份|票|天|日逾期)|"
    r"[一二三四五六七八九十百千万两]+(?:亿|万元|万份|万票|天)|百分之|分之[一二三四五六七八九]"
)
_DECISION = re.compile(
    r"达标|过线|合规|满足|触发|不足|有余|缺口|差[几多]|要补|超标|"
    r"属[于哪]|[一二三哪几]档|归[入为哪]|[分划]为|下限|临界|重点核查|"
    r"能否|能开|能通过|可否|是否|必须|一律|强制|通过[吗了]|如何判|怎么判|够不够"
)
_EXCEPTION = re.compile(
    r"例外|除外|豁免|但书|相互冲突|适用冲突|以谁为准|优先适用|"
    r"(?:已知|明知|知情|已清楚|已经知道).{0,60}(?:解除|解约|拒赔|赔付)|"
    r"(?:国务院决定|经批准|经同意|未经同意).{0,80}(?:贷款|放款|担保|兼营|质押|转让)"
)


def needs_deliberation(question: str) -> bool:
    text = "".join(unicodedata.normalize("NFKC", question).split())
    return bool(
        _EXCEPTION.search(text) or (_EXPOSURE.search(text) and _DECISION.search(text))
    )


def chat_unavailable() -> AppException:
    return AppException(
        code="CHAT_UNAVAILABLE",
        message="问答服务暂时不可用，请稍后重试",
        status_code=503,
    )


async def _frames(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], payload: dict
) -> AsyncIterator[dict]:
    for attempt in range(_ADMISSION_ATTEMPTS):
        async with client.stream(
            "POST", url, headers=headers, json=payload
        ) as response:
            if response.status_code != 409 or attempt == _ADMISSION_ATTEMPTS - 1:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line:
                        yield json.loads(line)
                return
        # The preceding turn may still be disposing after its HTTP reader closed.
        await asyncio.sleep(0.05)


async def run_updates(
    request: ChatRequest,
    session: AsyncSession,
    pipelines: PipelineRegistry,
    settings: ChatSettings,
    request_id: str,
    turn: StartedTurn,
    *,
    attachments: Sequence[StoredChatAttachment] = (),
) -> AsyncIterator[ChatUpdate]:
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + settings.chat_timeout_seconds
    model_calls = tool_calls = 0
    try:
        async with (
            AsyncExitStack() as resources,
            aclosing(
                _run_turn(
                    resources,
                    request,
                    session,
                    pipelines,
                    settings,
                    turn,
                    request_id,
                    attachments=attachments,
                )
            ) as updates,
        ):
            while True:
                if loop.time() >= deadline:
                    raise TimeoutError
                async with asyncio.timeout_at(deadline):
                    update = await anext(updates, None)
                if update is None:
                    return
                if isinstance(update, ChatModelStep) and update.state == "running":
                    model_calls += 1
                if isinstance(update, ChatToolStep) and update.state == "running":
                    tool_calls += 1
                if isinstance(update, ChatResponse):
                    logger.info(
                        "chat_candidate_delivered turn_id=%s status=%s agent_model_calls=%d tool_calls=%d sources=%d",
                        turn.id,
                        update.status,
                        model_calls,
                        tool_calls,
                        len(update.citations),
                        extra={
                            "request_id": request_id,
                            "elapsed_ms": round((loop.time() - started) * 1000, 2),
                        },
                    )
                yield update
                if isinstance(update, ChatResponse):
                    return
    except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError) as error:
        # Identify the failing stage without logging the prompt, model output or exceptions containing them.
        origin = traceback.extract_tb(error.__traceback__)[-1]
        logger.warning(
            "chat_dsh_failed turn_id=%s reason=%s agent_model_calls=%d tool_calls=%d origin=%s:%d",
            turn.id,
            type(error).__name__,
            model_calls,
            tool_calls,
            origin.name,
            origin.lineno,
            extra={"request_id": request_id},
        )
        raise chat_unavailable() from error


async def _visible_history(
    history: Sequence[ChatTurn],
    document_ids: Sequence[UUID] | None,
    session: AsyncSession,
) -> list[ChatTurn]:
    """Filter out historical turns citing unpublished or out-of-scope documents."""
    if not history:
        return []
    allowed = set(document_ids) if document_ids else None
    version_ids = {
        citation.version.id
        for item in history
        if item.result is not None
        for citation in item.result.citations
    }
    published_versions: set[tuple[UUID, UUID]] = set()
    if version_ids:
        async with session.begin():
            records = await DocumentVersionRepository(session).published_with_document(
                list(version_ids)
            )
        published_versions = {
            (document.id, version.id) for version, document in records
        }
    visible: list[ChatTurn] = []
    for item in history:
        citations = item.result.citations if item.result is not None else []
        if any(
            (allowed is not None and citation.document.id not in allowed)
            or (citation.document.id, citation.version.id) not in published_versions
            for citation in citations
        ):
            continue
        visible.append(item)
    return visible


async def _run_turn(
    resources: AsyncExitStack,
    request: ChatRequest,
    session: AsyncSession,
    pipelines: PipelineRegistry,
    settings: ChatSettings,
    turn: StartedTurn,
    request_id: str,
    *,
    attachments: Sequence[StoredChatAttachment] = (),
) -> AsyncIterator[ChatUpdate]:
    secret = settings.chat_dsh_token
    if secret is None or not secret.get_secret_value():
        raise chat_unavailable()
    base_url = str(settings.chat_dsh_url).rstrip("/")
    headers = {"Authorization": f"Bearer {secret.get_secret_value()}"}
    context = ChatContext()
    evidence = TurnEvidence()
    trace = turn.trace
    think = settings.chat_risk_thinking and needs_deliberation(request.question)
    trace.update(
        request_id=request_id,
        tools=[],
        models=[],
        as_of=context.as_of.isoformat(),
        reasoning_effort="low" if think else "off",
    )
    clock = trace.setdefault("api_ms", {})
    clock["agent_start"] = turn.elapsed_ms()
    if settings.chat_verified_lookup and not (
        turn.history or attachments or request.attachment_ids
    ):
        async with aclosing(
            verified_lookup(
                request, session, context, trace, settings.chat_max_tool_executions
            )
        ) as lookup:
            async for item in lookup:
                yield item
                if isinstance(item, ChatResponse):
                    return
    model_started = None
    visible_turns = await _visible_history(turn.history, request.document_ids, session)
    history = history_hints(visible_turns)
    history_ids = {hint["turn_id"] for hint in history}
    approved = {item.id: item for item in visible_turns if str(item.id) in history_ids}
    turn_started = time.perf_counter()
    ttft_ms: float | None = None
    model_calls = 0
    tool_calls = 0
    tool_total_ms = 0.0

    max_tools = settings.chat_max_tool_executions
    max_models = settings.chat_max_model_calls
    tools = ChatTools(
        request,
        session,
        pipelines,
        approved,
        search_pipeline=settings.chat_search_pipeline,
        max_tool_executions=max_tools,
    )

    attachment_block = format_attachments_for_prompt(attachments)
    prompt_question = (
        f"{request.question}\n\n{attachment_block}"
        if attachment_block
        else request.question
    )

    client = await resources.enter_async_context(
        httpx.AsyncClient(timeout=None, trust_env=False)
    )
    clock["dsh_request"] = turn.elapsed_ms()
    async with aclosing(
        _frames(
            client,
            f"{base_url}/turns",
            headers,
            {
                "request_id": request_id,
                "session_id": str(turn.session_id),
                "turn_id": str(turn.id),
                "question": prompt_question,
                "contract": {
                    "system_prompt": (
                        f"{SYSTEM_PROMPT}\n"
                        f"当前业务日期（Asia/Shanghai）：{context.as_of.isoformat()}。"
                        f"本轮最多查询 {max_tools} 次。"
                    ),
                    "tools": TOOL_DEFINITIONS,
                    "max_model_calls": max_models,
                    "think": think,
                },
                "history": history,
            },
        )
    ) as frames:
        for_tools = False
        pending_markup = ""
        pending_card_kind: str | None = None
        active_ui_fence: tuple[str, str] | None = None
        async for frame in frames:
            event = frame["type"]
            if "dsh_first_frame" not in clock:
                clock["dsh_first_frame"] = turn.elapsed_ms()
            if event in ("done", "error") and isinstance(frame.get("timing"), dict):
                trace["dsh"] = frame["timing"]
            if event == "tool":
                name = frame["name"]
                if name not in PUBLIC_TOOLS:
                    raise ValueError("Unexpected DSH tool")
                if not for_tools:
                    yield ChatProgress(stage="retrieving")
                    for_tools = True
                args = parse_tool_arguments(name, frame["arguments"])
                step = ChatToolStep(
                    id=frame["id"],
                    tool=cast(ChatToolName, name),
                    state="running",
                    target=tool_target(args),
                )
                yield step
                tool_started = time.perf_counter()
                entry = dict(
                    request_id=request_id,
                    turn_id=str(turn.id),
                    tool_id=step.id,
                    start_ms=turn.elapsed_ms(),
                    name=name,
                    args=safe_args(args.model_dump(mode="json"))
                    if args and not attachments
                    else None,
                )
                trace["tools"].append(entry)
                with capture_searches(entry):
                    result = await tools.execute(name, args, context)
                if attachments:
                    for search in entry.get("searches", []):
                        search["request"].pop("query", None)
                tool_ms = (time.perf_counter() - tool_started) * 1000
                tool_calls += 1
                tool_total_ms += tool_ms
                logger.info(
                    "chat_tool_completed: request_id=%s tool=%s status=%s duration_ms=%.1f",
                    request_id,
                    name,
                    "failed" if result.get("error") else "completed",
                    tool_ms,
                )
                visible = evidence.record(result)
                visible["remaining_tool_calls"] = tools.remaining_calls
                entry["budget"] = safe_args(tools.last_budget)
                if attachments:
                    entry["budget"].pop("effective_args", None)
                entry.update(
                    end_ms=turn.elapsed_ms(),
                    elapsed_ms=round(tool_ms, 2),
                    error=result.get("error"),
                    remaining=tools.remaining_calls,
                    visible=visible_sources(visible, evidence.by_alias),
                    truncated=[
                        s["id"]
                        for s in visible.get("evidence", [])
                        if s.get("truncated")
                    ],
                )
                receipt = await client.post(
                    f"{base_url}/turns/{turn.id}/tools/{quote(step.id, safe='')}",
                    headers=headers,
                    json=visible,
                )
                receipt.raise_for_status()
                entry["receipt_ms"] = turn.elapsed_ms()
                yield step.model_copy(
                    update={
                        "state": "failed" if result.get("error") else "completed",
                        "summary": tool_summary(name, result),
                    }
                )
            elif event == "start":
                for_tools = False
                pending_markup = ""
                active_ui_fence = None
                if pending_card_kind is not None:
                    pending_card_kind = None
                    yield ChatCardPlaceholder(kind=None)
                model_calls += 1
                model_started = time.perf_counter()
                if "attempt" in frame:
                    yield ChatModelStep(attempt=frame["attempt"], state="running")
                yield ChatProgress(stage="generating")
            elif event == "end":
                trace["models"].append(
                    dict(
                        attempt=frame["attempt"],
                        state=frame["state"],
                        start_ms=round((model_started - turn.started_at) * 1000, 2)
                        if model_started
                        else None,
                        end_ms=turn.elapsed_ms(),
                        usage=frame.get("usage"),
                        elapsed_ms=round(
                            (time.perf_counter() - model_started) * 1000, 2
                        )
                        if model_started
                        else None,
                    )
                )
                yield ChatModelStep(attempt=frame["attempt"], state=frame["state"])
            elif event == "text":
                text, pending_markup, active_ui_fence = split_draft_stream(
                    pending_markup + frame["text"], active_ui_fence
                )
                if text:
                    if ttft_ms is None:
                        ttft_ms = (time.perf_counter() - turn_started) * 1000
                    yield ChatAnswerDelta(text=text)
                next_card_kind = (
                    None
                    if active_ui_fence is not None
                    else pending_ui_card_kind(pending_markup)
                )
                if next_card_kind != pending_card_kind:
                    pending_card_kind = next_card_kind
                    yield ChatCardPlaceholder(kind=next_card_kind)
            elif event == "done":
                clock["review_start"] = turn.elapsed_ms()
                finish = deliver
                if frame.get("truncated") is True:
                    trace["output_truncated"] = True
                    logger.warning("chat_output_limit turn_id=%s", turn.id)
                    finish = truncated_delivery
                paragraphs, response = await finish(
                    frame["text"],
                    request,
                    context,
                    evidence,
                    session,
                )
                clock["review_end"] = turn.elapsed_ms()
                total_ms = (time.perf_counter() - turn_started) * 1000
                if ttft_ms is None:
                    ttft_ms = total_ms
                logger.info(
                    "chat_turn_completed: request_id=%s turn_id=%s model_calls=%d "
                    "tool_calls=%d tool_total_ms=%.1f ttft_ms=%.1f total_ms=%.1f",
                    request_id,
                    turn.id,
                    model_calls,
                    tool_calls,
                    tool_total_ms,
                    ttft_ms,
                    total_ms,
                )
                trace.update(
                    draft=safe_text(frame["text"]) if not attachments else None,
                    citation_numbers=citation_map(
                        response, evidence.by_alias, context.version_evidence
                    ),
                    versions={
                        k: str(v.version_id)
                        for k, v in context.version_evidence.items()
                    },
                    ttft_ms=round(ttft_ms, 2),
                    total_ms=round(total_ms, 2),
                    model_calls=model_calls,
                    budget=max_tools,
                    tool_calls=tool_calls,
                )
                for paragraph in paragraphs:
                    yield paragraph
                yield response
                return
            else:
                raise ValueError("DSH turn did not complete")
    raise chat_unavailable()
