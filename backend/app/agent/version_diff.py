"""compare_document_versions：对比某部已发布制度的新旧版本条文变化。"""

import re
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import article_label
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
    list_comparable_versions,
    normalize_article_key,
)
from app.services.version_diff import (
    compare_document_versions as run_version_diff,
)

MAX_DIFF_CHANGES = 12
_CONTENT_EXCERPT = 450
_DECREE_NUMBER = re.compile(r"(?:第\s*\d+\s*号|[〔\[]\s*\d{4}\s*[〕\]]\s*\d+\s*号)")


class CompareVersionsArguments(DocumentLookupArguments):
    article: str | None = Field(
        default=None,
        max_length=64,
        description="仅看指定条号的变动，如第三十条",
    )
    limit: int = Field(
        default=MAX_DIFF_CHANGES,
        ge=1,
        le=20,
        description="最多返回的变动条文数",
    )


async def _resolve_document(
    reference: str | UUID,
    document_ids: list[UUID] | None,
    session: AsyncSession,
) -> tuple[UUID | None, dict | None]:
    async with session.begin():
        repo = DocumentVersionRepository(session)
        rows = await repo.match_published_reference(
            reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if not rows:
            wanted = canonical_key(reference) if isinstance(reference, str) else None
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
    *,
    question: str = "",
    edition_years: set[str] | None = None,
) -> dict:
    document_id, err = await _resolve_document(args.reference, document_ids, session)
    if err is not None or document_id is None:
        return err or {"error": "DOCUMENT_NOT_FOUND"}

    # Resolve requested articles before truncation, including unchanged ones.
    labels = re.findall(
        r"第\s*[0-9零〇一二两三四五六七八九十百千]+\s*条(?:之[0-9零〇一二两三四五六七八九十百千]+)?",
        args.article or question,
    )
    wanted = {key for label in labels if (key := article_label(label))}
    if args.article and not wanted:
        if not (key := article_label(args.article)):
            return {"error": "INVALID_ARTICLE"}
        wanted.add(key)
    base_id = None
    if edition_years:
        year_re = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")

        def _version_years(version) -> set[str]:
            years: set[str] = set()
            if version.published_date:
                years.add(str(version.published_date.year))
            if version.effective_date:
                years.add(str(version.effective_date.year))
            for field_text in (version.version_note, version.document_number):
                if field_text:
                    years.update(year_re.findall(field_text))
            return years

        versions = (await list_comparable_versions(document_id, session)).items
        matches = [
            v
            for v in versions
            if v.status == "archived" and (_version_years(v) & edition_years)
        ]
        if len(matches) > 1:
            return {
                "error": "DOCUMENT_AMBIGUOUS",
                "message": "匹配到多个符合年份的历史归档版本，请指明发布日期或文号。",
                "versions": [
                    {
                        "version_id": str(v.id),
                        "version_note": v.version_note,
                        "document_number": v.document_number,
                        "published_date": v.published_date.isoformat()
                        if v.published_date
                        else None,
                        "effective_date": v.effective_date.isoformat()
                        if v.effective_date
                        else None,
                    }
                    for v in matches[:MAX_DOCUMENT_MATCHES]
                ],
            }
        if matches:
            base_id = matches[0].id
    base_document_title: str | None = None
    try:
        diff = await run_version_diff(
            document_id,
            session,
            base_version_id=base_id,
            include_unchanged=bool(wanted),
        )
    except AppException as error:
        if error.code != "VERSION_DIFF_UNAVAILABLE":
            return {"error": error.code, "message": error.message}
        # 若同文档无归档旧版，尝试通过知识图谱的 repeals 关系找到被废止的前身制度进行跨文档对比
        async with session.begin():
            graph = GraphRepository(session)
            predecessors = {
                rel.target_document_id
                for rel in await graph.visible_touching({document_id}, [], ["repeals"])
                if rel.source_document_id == document_id
                and rel.target_document_id is not None
                and rel.target_document_id != document_id
                and (document_ids is None or rel.target_document_id in document_ids)
            }
            published = await graph.published_documents(predecessors)
        if not published:
            return {"error": error.code, "message": error.message}
        if len(published) > 1:
            return {
                "error": "DOCUMENT_AMBIGUOUS",
                "message": "该制度废止了多部制度，请核对要比较的前身制度。",
                "documents": [
                    {"document_id": str(doc.id), "title": doc.title}
                    for doc, _ in sorted(
                        published.values(), key=lambda pair: pair[0].title
                    )[:MAX_DOCUMENT_MATCHES]
                ],
            }
        predecessor, _ = next(iter(published.values()))
        predecessor_id, base_document_title = predecessor.id, predecessor.title
        try:
            diff = await compare_document_pair(
                predecessor_id, document_id, session, include_unchanged=bool(wanted)
            )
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
    if wanted:
        items = [item for item in items if article_label(item.article) in wanted]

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

    changes = []
    for item in shown:
        entry: dict = {
            "article": item.article,
            "change_type": item.change_type,
        }
        if item.change_type != "removed":
            chunk = chunks_by_article.get(normalize_article_key(item.article))
            if chunk is not None and chunk.id in context.evidence_ids:
                entry["evidence_id"] = chunk.id
        if item.base_content is not None:
            entry["base_content"] = item.base_content[:_CONTENT_EXCERPT]
        if item.target_content is not None:
            entry["target_content"] = item.target_content[:_CONTENT_EXCERPT]
        for field in ("base_content", "target_content"):
            if len(getattr(item, field) or "") > _CONTENT_EXCERPT:
                entry[field + "_truncated"] = True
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
    target_label = (
        target_tag if same_doc else f"《{diff.document_title}》（{target_tag}）"
    )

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
        "comparison_basis": "按条号对齐，新增、删除不代表义务首次出现或取消。须按主题核实两版原文及迁移章节。",
        "total_changes": len(items),
        "truncated": len(items) > len(shown),
        "changes": changes,
    }
    if wanted:
        result["missing_articles"] = sorted(
            wanted - {article_label(i.article) for i in items}
        )
        result["comparison_basis"] += "仅依据返回的两版原文回答，未返回的条文不得猜测。"
    # The public diff card only supports edits. Unchanged text remains
    # available to the model and must never be rendered as a modification.
    edits = [c for c in changes if c["change_type"] != "unchanged"]
    if edits:
        widget_items = []
        for entry in edits[:6]:
            w_item: dict = {
                "article": entry["article"],
                "change_type": entry["change_type"],
            }
            if "base_content" in entry:
                raw_old = entry["base_content"]
                w_item["old_text"] = (
                    raw_old if len(raw_old) <= 260 else raw_old[:260] + "…"
                )
            if "target_content" in entry:
                raw_new = entry["target_content"]
                w_item["new_text"] = (
                    raw_new if len(raw_new) <= 260 else raw_new[:260] + "…"
                )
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
            "truncated": len(items) > len(shown) or len(edits) > len(widget_items),
        }
        result["widget"] = widget
        if version_evidence_id:
            context.diff_widgets[version_evidence_id] = widget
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
                "diff_articles": [
                    item.article
                    for item in diff.items
                    if item.change_type != "unchanged"
                ],
            }
        )
    if chunk_evidence:
        evidence_list.extend(chunk_evidence)
    if evidence_list:
        result["evidence"] = evidence_list
    return result
