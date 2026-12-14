import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import cast, get_args
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import SYSTEM_PROMPT, ChatContext, history_hints
from app.agent.delivery import TurnEvidence, deliver, split_stream_text
from app.agent.tools import (
    TOOL_DEFINITIONS,
    ChatTools,
    parse_tool_arguments,
    tool_summary,
    tool_target,
)
from app.core.config import ChatSettings
from app.core.exceptions import AppException
from app.rag.pipelines import PipelineRegistry
from app.repositories.documents import DocumentVersionRepository
from app.schemas.chat import (
    ChatAnswerDelta,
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
    | ChatParagraph
    | ChatResponse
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
            httpx.AsyncClient(timeout=None, trust_env=False) as client,
            aclosing(
                _run_turn(
                    client,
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
        logger.warning(
            "chat_dsh_failed turn_id=%s reason=%s detail=%s agent_model_calls=%d tool_calls=%d",
            turn.id,
            type(error).__name__,
            str(error)[:160],
            model_calls,
            tool_calls,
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
    client: httpx.AsyncClient,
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

    async with aclosing(
        _frames(
            client,
            f"{base_url}/turns",
            headers,
            {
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
                },
                "history": history,
            },
        )
    ) as frames:
        for_tools = False
        pending_markup = ""
        async for frame in frames:
            event = frame["type"]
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
                result = await tools.execute(name, args, context)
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
                receipt = await client.post(
                    f"{base_url}/turns/{turn.id}/tools/{quote(step.id, safe='')}",
                    headers=headers,
                    json=evidence.record(result),
                )
                receipt.raise_for_status()
                yield step.model_copy(
                    update={
                        "state": "failed" if result.get("error") else "completed",
                        "summary": tool_summary(name, result),
                    }
                )
            elif event == "start":
                for_tools = False
                pending_markup = ""
                model_calls += 1
                if "attempt" in frame:
                    yield ChatModelStep(attempt=frame["attempt"], state="running")
                yield ChatProgress(stage="generating")
            elif event == "end":
                yield ChatModelStep(attempt=frame["attempt"], state=frame["state"])
            elif event == "text":
                text, pending_markup = split_stream_text(pending_markup + frame["text"])
                if text:
                    if ttft_ms is None:
                        ttft_ms = (time.perf_counter() - turn_started) * 1000
                    yield ChatAnswerDelta(text=text)
            elif event == "done":
                paragraphs, response = await deliver(
                    frame["text"],
                    request,
                    context,
                    evidence,
                    session,
                )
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
                for paragraph in paragraphs:
                    yield paragraph
                yield response
                return
            else:
                raise ValueError("DSH turn did not complete")
    raise chat_unavailable()
