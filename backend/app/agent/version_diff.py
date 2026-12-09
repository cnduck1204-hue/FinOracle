"""compare_document_versions：对比某部已发布制度的新旧版本条文变化。"""

import re
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_chunk, reference_from_version
from app.agent.context import ChatContext
from app.agent.regulations import (
    MAX_DOCUMENT_MATCHES,
    DocumentLookupArguments,
    document_ambiguity,
)
from app.core.exceptions import AppException
from app.graph import canonical_key
from app.models.document import DocumentChunk
from app.rag import DEFAULT_INGEST
from app.repositories.documents import DocumentVersionRepository
from app.repositories.graph import GraphRepository
from app.services.version_diff import (
    compare_document_pair,
    compare_document_versions as run_version_diff,
)
from app.services.version_diff import (
    normalize_article_key,
)

MAX_DIFF_CHANGES = 12
_CONTENT_EXCERPT = 450
_DECREE_NUMBER = re.compile(r"(?:第\s*\d+\s*号|[〔\[]\s*\d{4}\s*[〕\]]\s*\d+\s*号)")


class CompareVersionsArguments(DocumentLookupArguments):
    article: str | None = Field(
        default=None,
        max_length=64,
        description="可选：只查看指定条号（如“第三十条”）的新旧版本变化；省略则返回主要变动摘要",
    )
    limit: int = Field(
        default=MAX_DIFF_CHANGES,
        ge=1,
        le=20,
        description="最多返回的变动条文数",
    )


async def _resolve_document(
    reference: str,
    document_ids: list[UUID] | None,
    session: AsyncSession,
) -> tuple[UUID | None, dict | None]:
    async with session.begin():
        repo = DocumentVersionRepository(session)
        rows = await repo.match_published_reference(
            reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if not rows:
            wanted = canonical_key(reference)
            if wanted:
                all_rows = await repo.list_published_with_documents()
                allowed = set(document_ids) if document_ids else None
                matched = [
                    (doc.id, doc.title, ver.document_number)
                    for doc, ver in all_rows
                    if (allowed is None or doc.id in allowed)
                    and (
                        canonical_key(doc.title) == wanted
                        or wanted in canonical_key(doc.title)
                    )
                ]
                if len(matched) == 1:
                    return matched[0][0], None
                if len(matched) > 1:
                    return None, {
                        "error": "DOCUMENT_AMBIGUOUS",
                        "candidates": [
                            {"document_id": str(d_id), "title": title}
                            for d_id, title, _ in matched[:MAX_DOCUMENT_MATCHES]
                        ],
                    }
            return None, {"error": "DOCUMENT_NOT_FOUND"}
        if len(rows) > 1:
            return None, document_ambiguity(rows)
        return rows[0].document_id, None


async def compare_versions_tool(
    args: CompareVersionsArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    document_id, err = await _resolve_document(args.document, document_ids, session)
    if err is not None or document_id is None:
        return err or {"error": "DOCUMENT_NOT_FOUND"}

    base_document_title: str | None = None
    try:
        diff = await run_version_diff(document_id, session)
    except AppException as error:
        if error.code != "VERSION_DIFF_UNAVAILABLE":
            return {"error": error.code, "message": error.message}
        # 若同文档无归档旧版，尝试通过知识图谱的 repeals 关系找到被废止的前身制度进行跨文档对比
        predecessor_id: UUID | None = None
        async with session.begin():
            graph = GraphRepository(session)
            repeal_edges = [
                rel
                for rel in await graph.visible_touching(
                    {document_id}, [], ["repeals"]
                )
                if rel.source_document_id == document_id
                and rel.target_document_id is not None
                and rel.target_document_id != document_id
                and (document_ids is None or rel.target_document_id in document_ids)
            ]
            if repeal_edges:
                pub_map = await graph.published_documents(
                    [document_id, *(rel.target_document_id for rel in repeal_edges if rel.target_document_id)]
                )
                cur_pair = pub_map.get(document_id)
                cur_key = canonical_key(cur_pair[0].title) if cur_pair else ""
                best_score = -1
                for rel in repeal_edges:
                    target_pair = pub_map.get(rel.target_document_id) if rel.target_document_id else None
                    if target_pair is None:
                        continue
                    cand_title = target_pair[0].title
                    cand_key = canonical_key(cand_title)
                    overlap = sum(1 for ch in set(cur_key) if ch in cand_key)
                    if cur_key and (cur_key in cand_key or cand_key in cur_key):
                        overlap += 20
                    if overlap > best_score:
                        best_score = overlap
                        predecessor_id = rel.target_document_id
                        base_document_title = cand_title
        if predecessor_id is None:
            return {"error": error.code, "message": error.message}
        try:
            diff = await compare_document_pair(predecessor_id, document_id, session)
        except AppException as pair_error:
            return {"error": pair_error.code, "message": pair_error.message}

    async with session.begin():
        records = await DocumentVersionRepository(session).published_with_document(
            [diff.target_version.id]
        )
        target_chunks: list[DocumentChunk] = []
        if records:
            chunk_rows = await session.execute(
                select(DocumentChunk)
                .where(
                    DocumentChunk.version_id == diff.target_version.id,
                    DocumentChunk.ingest == DEFAULT_INGEST,
                )
                .order_by(DocumentChunk.ordinal)
            )
            target_chunks = list(chunk_rows.scalars().all())
    version_evidence: dict | None = None
    version_evidence_id: str | None = None
    chunks_by_article: dict[str, DocumentChunk] = {}
    if records:
        ev = context.add_version_evidence(
            reference_from_version(*records[0]),
            requested_version_found=True,
            kind="diff",
        )
        version_evidence = ev
        version_evidence_id = ev["id"]
        for chunk in target_chunks:
            key = normalize_article_key(chunk.article)
            if key and key not in chunks_by_article:
                chunks_by_article[key] = chunk

    items = diff.items
    if args.article:
        wanted = normalize_article_key(args.article)
        items = [
            item
            for item in items
            if item.article == wanted or (wanted and wanted in item.article)
        ]

    if len(items) <= args.limit:
        shown = list(items)
    else:
        # 优先保底纳入 added / removed 条目，避免被大量 modified 挤出截断窗口，同时保持原序
        priority_indices = [
            idx
            for idx, item in enumerate(items)
            if item.change_type in {"added", "removed"}
        ]
        selected: set[int] = set(priority_indices[: args.limit])
        for idx in range(len(items)):
            if len(selected) >= args.limit:
                break
            selected.add(idx)
        shown = [items[idx] for idx in sorted(selected)]

    matched_refs = []
    seen_chunk_ids: set[int] = set()
    if records:
        target_ver, target_doc = records[0]
        for item in shown:
            if item.change_type == "removed":
                continue
            chunk = chunks_by_article.get(normalize_article_key(item.article))
            if chunk is not None and chunk.id not in seen_chunk_ids:
                seen_chunk_ids.add(chunk.id)
                matched_refs.append(reference_from_chunk(chunk, target_ver, target_doc))
    chunk_evidence = (
        context.add_evidence(matched_refs, excerpt_limit=600) if matched_refs else []
    )
    valid_chunk_ids = {item["id"] for item in chunk_evidence}

    changes = []
    for item in shown:
        entry: dict = {
            "article": item.article,
            "change_type": item.change_type,
        }
        if item.change_type != "removed":
            chunk = chunks_by_article.get(normalize_article_key(item.article))
            if chunk is not None and chunk.id in valid_chunk_ids:
                entry["evidence_id"] = chunk.id
        if item.base_content is not None:
            entry["base_content"] = item.base_content[:_CONTENT_EXCERPT]
        if item.target_content is not None:
            entry["target_content"] = item.target_content[:_CONTENT_EXCERPT]
        changes.append(entry)

    base_published = (
        diff.base_version.published_date.isoformat()
        if diff.base_version.published_date
        else None
    )
    target_published = (
        diff.target_version.published_date.isoformat()
        if diff.target_version.published_date
        else None
    )
    target_effective = (
        diff.target_version.effective_date.isoformat()
        if diff.target_version.effective_date
        else None
    )

    same_doc = not base_document_title or base_document_title == diff.document_title
    base_tag = diff.base_version.version_note or base_published or "旧版"
    target_tag = (
        diff.target_version.version_note
        or (f"{target_effective} 施行" if target_effective else None)
        or target_published
        or "新版"
    )
    base_label = base_tag if same_doc else f"《{base_document_title}》（{base_tag}）"
    target_label = target_tag if same_doc else f"《{diff.document_title}》（{target_tag}）"

    result: dict = {
        "document": diff.document_title,
        "document_id": str(diff.document_id),
        "base_document": base_document_title or diff.document_title,
        "version_evidence_id": version_evidence_id,
        "base_version": {
            "version_note": diff.base_version.version_note,
            "published_date": base_published,
            "validity_status": diff.base_version.validity_status,
        },
        "target_version": {
            "version_note": diff.target_version.version_note,
            "published_date": target_published,
            "effective_date": target_effective,
            "validity_status": diff.target_version.validity_status,
        },
        "summary": diff.summary.model_dump(),
        "total_changes": len(items),
        "truncated": len(items) > len(shown),
        "changes": changes,
    }
    if changes:
        widget_items = []
        for entry in changes[:6]:
            w_item: dict = {
                "article": entry["article"],
                "change_type": entry["change_type"],
            }
            if "base_content" in entry:
                raw_old = entry["base_content"]
                w_item["old_text"] = raw_old if len(raw_old) <= 260 else raw_old[:260] + "…"
            if "target_content" in entry:
                raw_new = entry["target_content"]
                w_item["new_text"] = raw_new if len(raw_new) <= 260 else raw_new[:260] + "…"
            widget_items.append(w_item)
        widget = {
            "title": f"《{diff.document_title}》条文修订对比",
            "document": diff.document_title,
            "base_label": base_label,
            "target_label": target_label,
            "summary": {
                "added": diff.summary.added_count,
                "removed": diff.summary.removed_count,
                "modified": diff.summary.modified_count,
                "unchanged": diff.summary.unchanged_count,
            },
            "items": widget_items,
            "truncated": len(items) > len(widget_items),
        }
        result["widget"] = widget
        context.auto_widgets.append(("ui:version-diff", widget))
    evidence_list: list[dict] = []
    if version_evidence is not None:
        doc_nums: list[str] = []
        for num in (
            version_evidence.get("document_number"),
            diff.base_version.document_number,
        ):
            if num and num not in doc_nums:
                doc_nums.append(num)
        for item in diff.items:
            for text_part in (item.base_content or "", item.target_content or ""):
                for match in _DECREE_NUMBER.findall(text_part):
                    if match not in doc_nums:
                        doc_nums.append(match)
        evidence_list.append(
            {
                **version_evidence,
                **({"document_number": "\n".join(doc_nums)} if doc_nums else {}),
                "diff_articles": [item.article for item in diff.items],
            }
        )
    if chunk_evidence:
        evidence_list.extend(chunk_evidence)
    if evidence_list:
        result["evidence"] = evidence_list
    return result
