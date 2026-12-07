"""制度章节目录与关键条文概览工具（get_document_outline）。

用于支撑“总结整份制度”“生成合规自查清单”等宏观任务：按章节组织整部制度的目录结构，
并在字符预算内返回代表性关键条文及可引用的证据 ID。
"""

from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_chunk, reference_from_version
from app.agent.context import ChatContext
from app.agent.regulations import (
    MAX_DOCUMENT_MATCHES,
    DocumentLookupArguments,
    document_ambiguity,
)
from app.agent.relations import _match_short_name
from app.rag import DEFAULT_INGEST
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository

MAX_OUTLINE_CHUNKS = 14
_EXCERPT_LIMIT = 700


class OutlineArguments(DocumentLookupArguments):
    focus: str | None = Field(
        default=None,
        max_length=120,
        description="可选：重点关注的章节或主题关键词（如 监管要求、不达标后果、信息披露）",
    )


async def get_document_outline(
    args: OutlineArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    async with session.begin():
        version_repo = DocumentVersionRepository(session)
        matches = await version_repo.match_published_reference(
            args.reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if not matches and isinstance(args.reference, str):
            short_matches = await _match_short_name(
                GraphRepository(session), args.reference, document_ids
            )
            if short_matches:
                matches = await version_repo.match_published_reference(
                    short_matches[0].document_id,
                    document_ids,
                    limit=MAX_DOCUMENT_MATCHES,
                )
        if not matches:
            return {"error": "DOCUMENT_NOT_FOUND"}
        if len(matches) > 1:
            return document_ambiguity(matches)
        match = matches[0]
        records = await version_repo.published_with_document([match.version_id])
        if not records:
            return {"error": "DOCUMENT_NOT_FOUND"}
        version, document = records[0]
        chunks = [
            chunk
            for chunk in await DocumentChunkRepository(session).all_for_version(
                version.id
            )
            if chunk.ingest == DEFAULT_INGEST and chunk.content.strip()
        ]

    if not chunks:
        return {"error": "ARTICLE_NOT_FOUND"}

    # 收集章节目录
    chapters: list[str] = []
    for chunk in chunks:
        chapter = (chunk.chapter or "").strip()
        if chapter and chapter not in chapters:
            chapters.append(chapter)

    # 选出代表性关键条文：优先命中 focus 关键词，其次均匀覆盖各章首条与核心条款
    focus_terms = [
        term.strip()
        for term in (args.focus or "").replace("、", " ").replace("，", " ").split()
        if term.strip()
    ]
    selected_ids: list[int] = []
    seen_chapters: set[str] = set()

    if focus_terms:
        for chunk in chunks:
            haystack = f"{chunk.chapter} {chunk.section} {chunk.heading} {chunk.content}"
            if any(term in haystack for term in focus_terms):
                selected_ids.append(chunk.id)
                if len(selected_ids) >= MAX_OUTLINE_CHUNKS // 2:
                    break

    for chunk in chunks:
        if len(selected_ids) >= MAX_OUTLINE_CHUNKS:
            break
        chapter = (chunk.chapter or "").strip()
        if chapter and chapter not in seen_chapters and chunk.id not in selected_ids:
            seen_chapters.add(chapter)
            selected_ids.append(chunk.id)

    if len(selected_ids) < MAX_OUTLINE_CHUNKS:
        step = max(1, len(chunks) // MAX_OUTLINE_CHUNKS)
        for chunk in chunks[::step]:
            if len(selected_ids) >= MAX_OUTLINE_CHUNKS:
                break
            if chunk.id not in selected_ids:
                selected_ids.append(chunk.id)

    by_id = {chunk.id: chunk for chunk in chunks}
    ordered_chunks = [by_id[cid] for cid in selected_ids if cid in by_id]
    ordered_chunks.sort(key=lambda c: c.id)

    references = [
        reference_from_chunk(chunk, version, document) for chunk in ordered_chunks
    ]
    evidence = context.add_evidence(references, excerpt_limit=_EXCERPT_LIMIT)
    result: dict = {
        "document": document.title,
        "document_number": version.document_number,
        "effective_date": (
            version.effective_date.isoformat() if version.effective_date else None
        ),
        "validity_status": version.validity_status,
        "total_chunks": len(chunks),
        "chapters": chapters[:30],
        "evidence": evidence,
    }
    if hasattr(version, "validity_checked_at"):
        version_evidence = context.add_version_evidence(
            reference_from_version(version, document), requested_version_found=True
        )
        result["version_evidence"] = version_evidence
        result["version_evidence_id"] = version_evidence["id"]
    return result
