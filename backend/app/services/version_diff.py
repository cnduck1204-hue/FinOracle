"""轻量化新旧版本条文对比：直接利用 MySQL 中已保留的 published 与 archived 版本切片做条文级 diff。

不破坏 document_versions 每部制度最多一个 published 版本的唯一约束，也不改动 Milvus 归档清理逻辑。
"""

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.rag import DEFAULT_INGEST
from app.rag.parsing.text_utils import compact
from app.schemas.version_diff import (
    ArticleDiffItem,
    ComparableVersion,
    ComparableVersionsResponse,
    VersionDiffResponse,
    VersionDiffSummary,
)
from app.services.document_errors import document_not_found, version_not_found

_ARTICLE_HEAD_RE = re.compile(r"^第[零一二三四五六七八九十百千万两\d]+条")
_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def version_diff_unavailable(
    message: str = "该制度暂无可对比的历史版本",
) -> AppException:
    return AppException(
        code="VERSION_DIFF_UNAVAILABLE",
        message=message,
        status_code=409,
    )


def _to_comparable(version: DocumentVersion) -> ComparableVersion:
    return ComparableVersion(
        id=version.id,
        status=version.status,  # type: ignore[arg-type]
        version_note=version.version_note,
        document_number=version.document_number,
        published_date=version.published_date,
        effective_date=version.effective_date,
        validity_status=version.validity_status,  # type: ignore[arg-type]
        chunk_count=version.chunk_count,
        created_at=version.created_at,
    )


def normalize_article_key(article: str | None) -> str | None:
    """将条号规范化为“第X条”，统一去除空白与多余标点。"""
    if not article:
        return None
    cleaned = compact(article)
    match = _ARTICLE_HEAD_RE.match(cleaned)
    if match:
        return match[0]
    return cleaned or None


def _article_number(key: str) -> int:
    """提取条号中的数值，用于按条号自然排序；无法解析时返回一个大数保持原有相对顺序。"""
    inner = key.removeprefix("第").removesuffix("条")
    if inner.isdigit():
        return int(inner)
    total = 0
    current = 0
    matched_any = False
    for ch in inner:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
            matched_any = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
            matched_any = True
        else:
            return 10**9
    return total + current if matched_any else 10**9


def _normalize_compare_text(text: str) -> str:
    """比较条文是否实质变化时忽略纯空白、换行与常见全半角空格差异。"""
    return re.sub(r"[\s\u3000\xa0]+", "", text).strip()


@dataclass(slots=True)
class _ArticleEntry:
    key: str
    chapter: str
    content: str
    order: int


def _group_chunks_by_article(
    chunks: Sequence[DocumentChunk],
) -> dict[str, _ArticleEntry]:
    grouped: dict[str, list[DocumentChunk]] = {}
    order_map: dict[str, int] = {}
    for chunk in chunks:
        key = normalize_article_key(chunk.article)
        if not key:
            continue
        if key not in grouped:
            grouped[key] = []
            order_map[key] = chunk.ordinal
        grouped[key].append(chunk)

    entries: dict[str, _ArticleEntry] = {}
    for key, parts in grouped.items():
        parts.sort(key=lambda item: (item.ordinal, item.part))
        chapter = next((p.chapter for p in parts if p.chapter), "")
        content = "\n".join(p.content.strip() for p in parts if p.content.strip())
        entries[key] = _ArticleEntry(
            key=key, chapter=chapter, content=content, order=order_map[key]
        )
    return entries


def _build_diff_lines(base_text: str, target_text: str) -> list[str]:
    base_lines = [line.strip() for line in base_text.splitlines() if line.strip()]
    target_lines = [line.strip() for line in target_text.splitlines() if line.strip()]
    diff = list(
        difflib.unified_diff(
            base_lines,
            target_lines,
            fromfile="旧版本",
            tofile="新版本",
            lineterm="",
            n=1,
        )
    )
    # 去掉前两行 --- / +++ 文件头，保留 @@ 与 +/- 差异行
    return [line for line in diff[2:] if line]


async def _load_document_and_versions(
    document_id: UUID, session: AsyncSession
) -> tuple[Document, list[DocumentVersion]]:
    document = await session.get(Document, document_id)
    if document is None:
        raise document_not_found()
    rows = list(
        (
            await session.scalars(
                select(DocumentVersion)
                .where(
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.status.in_(("published", "archived")),
                )
                .order_by(DocumentVersion.created_at.desc(), DocumentVersion.id)
            )
        ).all()
    )
    if not any(v.status == "published" for v in rows):
        raise document_not_found()
    # 只保留有条文切片的版本，并将当前 published 版本排在最前
    comparable = [v for v in rows if v.chunk_count > 0]
    comparable.sort(
        key=lambda v: (0 if v.status == "published" else 1, -v.created_at.timestamp())
    )
    return document, comparable


async def list_comparable_versions(
    document_id: UUID, session: AsyncSession
) -> ComparableVersionsResponse:
    """列出某部已发布制度所有可用于条文对比的版本（含当前发布版与已归档历史版）。"""
    async with session.begin():
        document, versions = await _load_document_and_versions(document_id, session)
    return ComparableVersionsResponse(
        document_id=document.id,
        document_title=document.title,
        items=[_to_comparable(v) for v in versions],
    )


async def compare_document_versions(
    document_id: UUID,
    session: AsyncSession,
    *,
    base_version_id: UUID | None = None,
    target_version_id: UUID | None = None,
    include_unchanged: bool = False,
) -> VersionDiffResponse:
    """对比同一制度两个版本（默认：最新归档旧版 vs 当前发布新版）的条文新增、删除与修订。"""
    async with session.begin():
        document, versions = await _load_document_and_versions(document_id, session)
        by_id = {v.id: v for v in versions}

        if target_version_id is not None:
            target = by_id.get(target_version_id)
            if target is None:
                raise version_not_found()
        else:
            target = next((v for v in versions if v.status == "published"), None)
            if target is None:
                raise document_not_found()

        if base_version_id is not None:
            base = by_id.get(base_version_id)
            if base is None:
                raise version_not_found()
        else:
            base = next((v for v in versions if v.id != target.id), None)
            if base is None:
                raise version_diff_unavailable()

        if base.id == target.id:
            raise version_diff_unavailable("请选择两个不同的版本进行对比")

        chunks_rows = list(
            (
                await session.scalars(
                    select(DocumentChunk)
                    .where(
                        DocumentChunk.version_id.in_((base.id, target.id)),
                        DocumentChunk.ingest == DEFAULT_INGEST,
                    )
                    .order_by(DocumentChunk.ordinal, DocumentChunk.part)
                )
            ).all()
        )

    base_chunks = [c for c in chunks_rows if c.version_id == base.id]
    target_chunks = [c for c in chunks_rows if c.version_id == target.id]
    return _build_diff_response(
        document_id=document.id,
        document_title=document.title,
        base=base,
        target=target,
        base_chunks=base_chunks,
        target_chunks=target_chunks,
        include_unchanged=include_unchanged,
    )


async def compare_document_pair(
    base_document_id: UUID,
    target_document_id: UUID,
    session: AsyncSession,
    *,
    include_unchanged: bool = False,
) -> VersionDiffResponse:
    """对比两部存在新旧替代关系的已发布制度（如现行版 vs 已废止试行版）的条文差异。"""
    async with session.begin():
        _, base_versions = await _load_document_and_versions(base_document_id, session)
        target_doc, target_versions = await _load_document_and_versions(
            target_document_id, session
        )
        base = next((v for v in base_versions if v.status == "published"), None)
        target = next((v for v in target_versions if v.status == "published"), None)
        if base is None or target is None:
            raise version_diff_unavailable()
        chunks_rows = list(
            (
                await session.scalars(
                    select(DocumentChunk)
                    .where(
                        DocumentChunk.version_id.in_((base.id, target.id)),
                        DocumentChunk.ingest == DEFAULT_INGEST,
                    )
                    .order_by(DocumentChunk.ordinal, DocumentChunk.part)
                )
            ).all()
        )
    base_chunks = [c for c in chunks_rows if c.version_id == base.id]
    target_chunks = [c for c in chunks_rows if c.version_id == target.id]
    return _build_diff_response(
        document_id=target_doc.id,
        document_title=target_doc.title,
        base=base,
        target=target,
        base_chunks=base_chunks,
        target_chunks=target_chunks,
        include_unchanged=include_unchanged,
    )


def _build_diff_response(
    *,
    document_id: UUID,
    document_title: str,
    base: DocumentVersion,
    target: DocumentVersion,
    base_chunks: Sequence[DocumentChunk],
    target_chunks: Sequence[DocumentChunk],
    include_unchanged: bool = False,
) -> VersionDiffResponse:
    base_articles = _group_chunks_by_article(base_chunks)
    target_articles = _group_chunks_by_article(target_chunks)

    all_keys = sorted(
        set(base_articles) | set(target_articles),
        key=lambda k: (
            _article_number(k),
            target_articles[k].order
            if k in target_articles
            else base_articles[k].order,
            k,
        ),
    )

    added = removed = modified = unchanged = 0
    items: list[ArticleDiffItem] = []

    for key in all_keys:
        b = base_articles.get(key)
        t = target_articles.get(key)
        if b is None and t is not None:
            added += 1
            items.append(
                ArticleDiffItem(
                    article=key,
                    change_type="added",
                    target_chapter=t.chapter,
                    target_content=t.content,
                )
            )
        elif b is not None and t is None:
            removed += 1
            items.append(
                ArticleDiffItem(
                    article=key,
                    change_type="removed",
                    base_chapter=b.chapter,
                    base_content=b.content,
                )
            )
        elif b is not None and t is not None:
            if _normalize_compare_text(b.content) == _normalize_compare_text(t.content):
                unchanged += 1
                if include_unchanged:
                    items.append(
                        ArticleDiffItem(
                            article=key,
                            change_type="unchanged",
                            base_chapter=b.chapter,
                            target_chapter=t.chapter,
                            base_content=b.content,
                            target_content=t.content,
                        )
                    )
            else:
                modified += 1
                items.append(
                    ArticleDiffItem(
                        article=key,
                        change_type="modified",
                        base_chapter=b.chapter,
                        target_chapter=t.chapter,
                        base_content=b.content,
                        target_content=t.content,
                        diff_lines=_build_diff_lines(b.content, t.content),
                    )
                )

    return VersionDiffResponse(
        document_id=document_id,
        document_title=document_title,
        base_version=_to_comparable(base),
        target_version=_to_comparable(target),
        summary=VersionDiffSummary(
            total_base=len(base_articles),
            total_target=len(target_articles),
            added_count=added,
            removed_count=removed,
            modified_count=modified,
            unchanged_count=unchanged,
        ),
        items=items,
    )
