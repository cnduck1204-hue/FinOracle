"""对话内临时附件上传、解析/OCR 与 Redis 短期缓存服务。

临时附件仅绑定上传者本人（按 user_id 隔离），默认保留 2 小时，不进入正式制度库或向量库。
"""

import json
from collections.abc import Sequence
from uuid import UUID, uuid4

from fastapi import UploadFile
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import ParsingSettings
from app.core.exceptions import AppException
from app.rag.parsing.parameters import ParseRequest
from app.schemas.chat import ChatAttachmentResponse
from app.services import document_parsing

ATTACHMENT_TTL_SECONDS = 7200
MAX_ATTACHMENT_CHARS = 12_000
MAX_TOTAL_PROMPT_CHARS = 14_000
_EXCERPT_CHARS = 240


class StoredChatAttachment(BaseModel):
    id: UUID
    file_name: str
    file_type: str
    char_count: int
    page_count: int | None = None
    ocr_used: bool = False
    truncated: bool = False
    excerpt: str
    content: str


def _redis_key(user_id: UUID, attachment_id: UUID) -> str:
    return f"chat:attachment:{user_id}:{attachment_id}"


def _attachment_not_found() -> AppException:
    return AppException(
        code="CHAT_ATTACHMENT_NOT_FOUND",
        message="附件已过期或不存在，请重新上传",
        status_code=404,
    )


def _attachment_empty() -> AppException:
    return AppException(
        code="CHAT_ATTACHMENT_EMPTY",
        message="未能从文件中提取到有效文字，请确认文件未损坏或上传更清晰的扫描件",
        status_code=422,
    )


def _attachment_unavailable() -> AppException:
    return AppException(
        code="CHAT_ATTACHMENT_UNAVAILABLE",
        message="附件暂存服务暂时不可用，请稍后重试",
        status_code=503,
    )


async def parse_and_store_attachment(
    upload: UploadFile,
    user_id: UUID,
    cache: Redis,
    settings: ParsingSettings,
) -> ChatAttachmentResponse:
    """同步解析上传文档或图片（自动启用 OCR），缓存正文到 Redis 并返回元信息。"""
    parsed = await document_parsing.parse_upload(
        upload,
        ParseRequest(ocr="auto", include_blocks=False),
        settings,
    )
    parts = [chunk.content.strip() for chunk in parsed.chunks if chunk.content.strip()]
    full_text = "\n\n".join(parts).strip()
    if not full_text:
        raise _attachment_empty()

    truncated = len(full_text) > MAX_ATTACHMENT_CHARS
    stored_text = full_text[:MAX_ATTACHMENT_CHARS]
    excerpt = full_text[:_EXCERPT_CHARS].replace("\n", " ").strip()
    if len(full_text) > _EXCERPT_CHARS:
        excerpt += "…"

    image_types = {"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"}
    stats = getattr(parsed, "stats", None)
    ocr_pages = getattr(stats, "ocr_pages", 0) if stats is not None else 0
    ocr_used = bool(
        parsed.ocr_provider and (parsed.file_type in image_types or ocr_pages > 0)
    )

    attachment_id = uuid4()
    record = StoredChatAttachment(
        id=attachment_id,
        file_name=parsed.file_name or "未命名附件",
        file_type=parsed.file_type,
        char_count=len(full_text),
        page_count=parsed.page_count,
        ocr_used=ocr_used,
        truncated=truncated,
        excerpt=excerpt,
        content=stored_text,
    )
    try:
        await cache.set(
            _redis_key(user_id, attachment_id),
            record.model_dump_json(),
            ex=ATTACHMENT_TTL_SECONDS,
        )
    except RedisError as error:
        raise _attachment_unavailable() from error

    return ChatAttachmentResponse(
        id=record.id,
        file_name=record.file_name,
        file_type=record.file_type,
        char_count=record.char_count,
        page_count=record.page_count,
        ocr_used=record.ocr_used,
        truncated=record.truncated,
        excerpt=record.excerpt,
    )


async def load_attachments(
    attachment_ids: Sequence[UUID],
    user_id: UUID,
    cache: Redis,
) -> list[StoredChatAttachment]:
    """按顺序读取当前用户的临时附件；任一附件缺失或不属于本人即报错。"""
    unique_ids = list(dict.fromkeys(attachment_ids))
    if not unique_ids:
        return []
    keys = [_redis_key(user_id, aid) for aid in unique_ids]
    try:
        raw_values = await cache.mget(keys)
    except RedisError as error:
        raise _attachment_unavailable() from error

    attachments: list[StoredChatAttachment] = []
    for raw in raw_values:
        if raw is None:
            raise _attachment_not_found()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        attachments.append(StoredChatAttachment.model_validate(json.loads(raw)))
    return attachments


def format_attachments_for_prompt(
    attachments: Sequence[StoredChatAttachment],
) -> str:
    """将临时附件拼装为带清晰边界标记的不可信外部数据块，供 Agent 阅读。"""
    if not attachments:
        return ""
    remaining = MAX_TOTAL_PROMPT_CHARS
    blocks: list[str] = []
    for item in attachments:
        if remaining <= 0:
            break
        body = item.content[:remaining]
        remaining -= len(body)
        pages = f' page_count="{item.page_count}"' if item.page_count is not None else ""
        ocr = "true" if item.ocr_used else "false"
        trunc = "true" if (item.truncated or len(body) < len(item.content)) else "false"
        blocks.append(
            f'<attachment file_name="{item.file_name}" file_type="{item.file_type}"'
            f'{pages} ocr_used="{ocr}" truncated="{trunc}">\n'
            f"{body}\n"
            f"</attachment>"
        )
    if not blocks:
        return ""
    return "<uploaded_attachments>\n" + "\n".join(blocks) + "\n</uploaded_attachments>"
