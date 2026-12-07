"""compare_document_versions：对比某部已发布制度的新旧版本条文变化。"""

from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_version
from app.agent.context import ChatContext
from app.agent.regulations import (
    MAX_DOCUMENT_MATCHES,
    DocumentLookupArguments,
    document_ambiguity,
)
from app.core.exceptions import AppException
from app.graph import canonical_key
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
    version_evidence: dict | None = None
    version_evidence_id: str | None = None
    if records:
        ev = context.add_version_evidence(
            reference_from_version(*records[0]),
            requested_version_found=True,
            kind="diff",
        )
        version_evidence = ev
        version_evidence_id = ev["id"]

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
    changes = []
    for item in shown:
        entry: dict = {
            "article": item.article,
            "change_type": item.change_type,
        }
        if item.base_content is not None:
            entry["base_content"] = item.base_content[:_CONTENT_EXCERPT]
        if item.target_content is not None:
            entry["target_content"] = item.target_content[:_CONTENT_EXCERPT]
        changes.append(entry)

    result: dict = {
        "document": diff.document_title,
        "document_id": str(diff.document_id),
        "base_document": base_document_title or diff.document_title,
        "version_evidence_id": version_evidence_id,
        "base_version": {
            "version_note": diff.base_version.version_note,
            "published_date": (
                diff.base_version.published_date.isoformat()
                if diff.base_version.published_date
                else None
            ),
            "validity_status": diff.base_version.validity_status,
        },
        "target_version": {
            "version_note": diff.target_version.version_note,
            "published_date": (
                diff.target_version.published_date.isoformat()
                if diff.target_version.published_date
                else None
            ),
            "effective_date": (
                diff.target_version.effective_date.isoformat()
                if diff.target_version.effective_date
                else None
            ),
            "validity_status": diff.target_version.validity_status,
        },
        "summary": diff.summary.model_dump(),
        "total_changes": len(items),
        "truncated": len(items) > len(shown),
        "changes": changes,
    }
    if version_evidence is not None:
        result["evidence"] = [
            {
                **version_evidence,
                "diff_articles": [item.article for item in diff.items],
            }
        ]
    return result
