import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import Annotated
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, File, Path, Query, Request, Response, UploadFile
from fastapi.sse import EventSourceResponse, ServerSentEvent
from redis.asyncio import Redis
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import dsh
from app.agent.citations import get_reference, get_version_reference
from app.api.dependencies import require_current_user
from app.cache.redis import get_redis
from app.core.config import ChatSettings, ParsingSettings, get_parsing_settings
from app.core.exceptions import AppException, get_request_id
from app.db.session import get_db
from app.models.user import User
from app.rag.pipelines import PipelineRegistry, get_pipeline_registry
from app.schemas.chat import (
    ChatAnswerDelta,
    ChatAttachmentResponse,
    ChatCardPlaceholder,
    ChatExecutionStep,
    ChatModelStep,
    ChatParagraph,
    ChatProgress,
    ChatReference,
    ChatRequest,
    ChatResponse,
    ChatSessionCreated,
    ChatSessionHistory,
    ChatSessionList,
    ChatSessionSummary,
    ChatSessionUpdate,
    ChatToolPreview,
    ChatToolStep,
    ChatTurnEnd,
    ChatVersionReference,
)
from app.services import chat_attachments, chat_sessions

router = APIRouter(dependencies=[Depends(require_current_user)])
logger = logging.getLogger(__name__)


@dataclass
class PreparedStream:
    payload: ChatRequest
    turn: chat_sessions.StartedTurn
    attachments: list[chat_attachments.StoredChatAttachment] = field(
        default_factory=list
    )
    paragraphs: list[ChatParagraph] = field(default_factory=list)
    execution: dict[int | str, ChatExecutionStep] = field(default_factory=dict)
    finished: bool = False
    end_state: ChatTurnEnd = "interrupted"
    revision: int = 0

    def frame(self, event: str, data: object) -> ServerSentEvent:
        self.revision += 1
        return ServerSentEvent(event=event, data=data, id=str(self.revision))

    def next_checkpoint(self, update: ChatParagraph) -> ChatResponse:
        paragraphs = [*self.paragraphs, update]
        return ChatResponse(
            status="partial",
            verified=update.verified if not self.paragraphs else None,
            answer="\n\n".join(paragraph.text for paragraph in paragraphs),
            citations=[
                citation for paragraph in paragraphs for citation in paragraph.citations
            ],
        )

    def settled_steps(self) -> list[ChatExecutionStep]:
        return [
            step.model_copy(update={"state": "interrupted"})
            if step.state == "running"
            else step
            for step in self.execution.values()
        ]


async def finish_incomplete(prepared: PreparedStream, session: AsyncSession) -> None:
    if prepared.finished:
        return
    # The producer can be cancelled midway through a read on the request session.
    with anyio.move_on_after(4, shield=True):
        try:
            async with AsyncSession(bind=session.bind) as cleanup:
                await chat_sessions.finish_turn(
                    cleanup,
                    prepared.turn,
                    prepared.end_state,
                    None,  # Recover the durable prefix in the terminal transaction.
                    execution=prepared.settled_steps(),
                )
                prepared.finished = True
        except SQLAlchemyError:
            logger.warning("chat_turn_terminal_write_failed")


async def prepare_stream(
    request: Request,
    payload: ChatRequest,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
    cache: Annotated[Redis, Depends(get_redis)],
) -> AsyncIterator[PreparedStream]:
    prepared = None
    try:
        with anyio.CancelScope(shield=True):
            attachments = (
                await chat_attachments.load_attachments(
                    payload.attachment_ids, user.id, cache
                )
                if payload.attachment_ids
                else []
            )
            stored_question = payload.question
            if attachments:
                names = "、".join(item.file_name for item in attachments)
                prefix = f"[附件：{names}]\n"
                stored_question = (prefix + payload.question)[:2000]
            started = getattr(request.state, "started_at", perf_counter())
            session_start_ms = round((perf_counter() - started) * 1000, 2)
            turn = await chat_sessions.start_turn(
                session,
                user.id,
                payload.session_id,
                stored_question,
                request_id=payload.request_id,
                document_ids=payload.document_ids,
            )
            turn = replace(turn, started_at=started)
            turn.trace["api_ms"] = {
                "session_start": session_start_ms,
                "session_ready": turn.elapsed_ms(),
            }
            prepared = PreparedStream(
                payload,
                turn,
                attachments=attachments,
                finished=turn.replay is not None,
            )
        yield prepared
    finally:
        if prepared is not None:
            await finish_incomplete(prepared, session)


@router.post(
    "/attachments",
    response_model=ChatAttachmentResponse,
    summary="上传对话临时附件并解析/OCR",
    description="支持 PDF、Word、Markdown、TXT、HTML 及常见图片扫描件（自动 OCR），仅本人 2 小时内有效，不入正式制度库。",
)
async def upload_attachment(
    file: Annotated[UploadFile, File(description="待解析或 OCR 的临时文件")],
    response: Response,
    user: Annotated[User, Depends(require_current_user)],
    cache: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[ParsingSettings, Depends(get_parsing_settings)],
) -> ChatAttachmentResponse:
    response.headers["Cache-Control"] = "no-store"
    return await chat_attachments.parse_and_store_attachment(
        file, user.id, cache, settings
    )


def stream_cache_control(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, no-transform"


@router.post(
    "/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(stream_cache_control)],
    summary="流式生成制度问答",
)
async def ask_stream(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    pipelines: Annotated[PipelineRegistry, Depends(get_pipeline_registry)],
    prepared: Annotated[PreparedStream, Depends(prepare_stream)],
) -> AsyncIterator[ServerSentEvent]:
    request_id = get_request_id(request)
    turn = prepared.turn
    clock = turn.trace.setdefault("api_ms", {})
    delivery = request.headers.get("X-Answer-Delivery")
    clock["turn_frame"] = turn.elapsed_ms()
    try:
        yield prepared.frame(
            "turn", {"session_id": str(turn.session_id), "turn_id": str(turn.id)}
        )
        if turn.replay is not None:
            if turn.replay.state == "completed" and turn.replay.result is not None:
                yield prepared.frame(
                    "done",
                    {
                        **turn.replay.result.model_dump(mode="json"),
                        "turn_id": str(turn.id),
                    },
                )
            else:
                yield prepared.frame(
                    "error",
                    {
                        "code": "CHAT_TURN_ALREADY_SETTLED",
                        "message": "本轮已结束，可在会话里查看结果",
                        "request_id": request_id,
                    },
                )
            return
        updates = dsh.run_updates(
            prepared.payload,
            session,
            pipelines,
            ChatSettings(),
            request_id,
            turn,
            attachments=prepared.attachments,
        )
        async with aclosing(updates):
            async for update in updates:
                data = update
                if isinstance(update, ChatProgress):
                    event = "progress"
                elif isinstance(update, ChatModelStep):
                    event = "model"
                    prepared.execution[update.attempt] = update
                elif isinstance(update, ChatToolStep):
                    event = "tool"
                    prepared.execution[update.id] = update
                elif isinstance(update, ChatAnswerDelta):
                    event = "answer_delta"
                    if update.text.strip() and "first_delta" not in clock:
                        clock["first_delta"] = turn.elapsed_ms()
                    # Opting into reviewed frames does not suppress real deltas.
                    if delivery == "checkpointed":
                        continue
                elif isinstance(update, ChatCardPlaceholder):
                    event = "card_placeholder"
                    if delivery == "checkpointed":
                        continue
                elif isinstance(update, ChatToolPreview):
                    event = "tool_preview"
                    if delivery == "checkpointed":
                        continue
                elif isinstance(update, ChatParagraph):
                    event = "paragraph"
                    clock.setdefault("first_paragraph", turn.elapsed_ms())
                    result = prepared.next_checkpoint(update)
                    if not await chat_sessions.checkpoint_turn(
                        session, turn, result, tuple(prepared.execution.values())
                    ):
                        raise AppException(
                            code="CHAT_TURN_EXPIRED",
                            message="当前轮次已结束，请重新提问",
                            status_code=409,
                        )
                    # Publish the optional review only after the durable write.
                    # An interrupted checkpoint remains partial on recovery.
                    if (
                        delivery == "preview-v2"
                        and not prepared.paragraphs
                        and update.verified
                    ):
                        data = update.reviewed_frame()
                    prepared.paragraphs.append(update)
                    clock.setdefault("first_checkpoint", turn.elapsed_ms())
                    if update.verified:
                        clock.setdefault("verified_frame", turn.elapsed_ms())
                else:
                    event = "done"
                    clock["persist_start"] = turn.elapsed_ms()
                    prepared.finished = await chat_sessions.finish_turn(
                        session,
                        turn,
                        "completed",
                        update,
                        execution=prepared.settled_steps(),
                    )
                    if not prepared.finished:
                        raise AppException(
                            code="CHAT_TURN_EXPIRED",
                            message="当前轮次已结束，请重新提问",
                            status_code=409,
                        )
                    logger.info(
                        "chat_persisted turn_id=%s persist_start_ms=%.2f",
                        turn.id,
                        clock["persist_start"],
                        extra={
                            "request_id": request_id,
                            "elapsed_ms": turn.elapsed_ms(),
                        },
                    )
                    data = {
                        **update.model_dump(mode="json"),
                        "turn_id": str(turn.id),
                    }
                yield prepared.frame(event, data)
    except Exception as error:
        if isinstance(error, AppException):
            report = error
        else:
            logger.error(
                "chat_stream_failed",
                extra={"request_id": request_id, "error_type": type(error).__name__},
            )
            report = dsh.chat_unavailable()
        prepared.end_state = "failed"
        await finish_incomplete(prepared, session)
        yield prepared.frame(
            "error",
            {
                "code": report.code,
                "message": report.message,
                "request_id": request_id,
            },
        )


@router.post("/sessions", status_code=201, summary="创建本人问答会话")
async def create_chat_session(
    response: Response,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChatSessionCreated:
    response.headers["Cache-Control"] = "no-store"
    return await chat_sessions.create(session, user.id)


@router.get("/sessions/{session_id}", summary="读取本人问答会话")
async def read_chat_session(
    session_id: UUID,
    response: Response,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_seq: Annotated[int | None, Query(ge=0)] = None,
    through_seq: Annotated[int | None, Query(ge=-1)] = None,
) -> ChatSessionHistory:
    response.headers["Cache-Control"] = "no-store"
    return await chat_sessions.read(
        session,
        user.id,
        session_id,
        limit=limit,
        before_seq=before_seq,
        through_seq=through_seq,
    )


@router.get("/sessions", summary="列出或搜索本人问答会话")
async def list_chat_sessions(
    response: Response,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
    archived: bool = False,
    q: Annotated[str, Query(max_length=100)] = "",
    cursor: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    pinned: bool | None = None,
) -> ChatSessionList:
    response.headers["Cache-Control"] = "no-store"
    return await chat_sessions.list_sessions(
        session,
        user.id,
        archived=archived,
        query=q.strip(),
        cursor=cursor,
        limit=limit,
        pinned=pinned,
    )


@router.patch("/sessions/{session_id}", summary="重命名、置顶或归档本人问答会话")
async def update_chat_session(
    session_id: UUID,
    payload: ChatSessionUpdate,
    response: Response,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChatSessionSummary:
    response.headers["Cache-Control"] = "no-store"
    return await chat_sessions.modify(session, user.id, session_id, payload)


@router.delete("/sessions/{session_id}", status_code=204, summary="删除本人问答会话")
async def delete_chat_session(
    session_id: UUID,
    user: Annotated[User, Depends(require_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await chat_sessions.delete(session, user.id, session_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/references/chunk/{chunk_id}", summary="读取问答引用的条文")
async def reference(
    chunk_id: Annotated[int, Path(gt=0)],
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChatReference:
    response.headers["Cache-Control"] = "no-store"
    return await get_reference(chunk_id, session)


@router.get("/references/version/{version_id}", summary="读取问答引用的版本时效")
async def version_reference(
    version_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChatVersionReference:
    response.headers["Cache-Control"] = "no-store"
    return await get_version_reference(version_id, session)
