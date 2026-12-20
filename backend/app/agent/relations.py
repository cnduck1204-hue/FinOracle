"""get_related_documents：查询一部制度与其他制度的关系，并给出可引用的原文依据。

只返回条文里写明、或管理员确认过的关系（引用、依据、修订、废止），不含按内容相近推断的关系：
推断不是监管事实，不能作为答复的依据。每条关系带上提及处所在条文，模型引用该条文的证据
标记来支撑“某制度废止了某制度”这类主张；没有记录不代表没有关系，工具结果里会如实注明。
"""

from typing import Literal, NamedTuple
from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_chunk
from app.agent.context import ChatContext
from app.agent.regulations import (
    MAX_DOCUMENT_MATCHES,
    DocumentLookupArguments,
    document_ambiguity,
)
from app.graph import canonical_key
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository

# 一次最多返回几条关系；同条文的多条关系共享同一条证据摘录，12 条可兼顾 5 条废止 + 上位法依据而不互相挤出
MAX_RELATIONS = 12
_EXCERPT_LIMIT = 1_500
_LABELS = {"repeals": "废止", "amends": "修订", "based_on": "依据", "cites": "引用"}
_PRIORITY = {"repeals": 0, "amends": 1, "based_on": 2, "cites": 3}

RelatedType = Literal["repeals", "amends", "based_on", "cites"]


class RelatedArguments(DocumentLookupArguments):
    relation_types: list[RelatedType] | None = Field(
        default=None,
        max_length=4,
        description="repeals 废止、amends 修订、based_on 依据、cites 引用；默认全部",
    )
    direction: Literal["outgoing", "incoming", "both"] = Field(
        default="both",
        description="outgoing 查它引用谁等，incoming 查谁引用它等",
    )


class _Match(NamedTuple):
    document_id: UUID
    title: str
    document_number: str | None


async def _match_short_name(
    graph: GraphRepository, reference: str, document_ids: list[UUID] | None
) -> list[_Match]:
    """登记标题带着“关于印发《…》的通知”之类外壳时，用户说的简称不会与它精确相等；
    按规范化名称再找一次。只在精确匹配落空时用。"""
    key = canonical_key(reference)
    if not key:
        return []
    candidates = [
        document_id
        for document_id, title, _ in await graph.title_index_entries()
        if canonical_key(title) == key
        and (document_ids is None or document_id in document_ids)
    ]
    found = await graph.published_documents(candidates)
    return sorted(
        (
            _Match(document.id, document.title, version.document_number)
            for document, version in found.values()
        ),
        key=lambda match: (match.title, str(match.document_id)),
    )[:MAX_DOCUMENT_MATCHES]


async def get_related_documents(
    args: RelatedArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    types = list(args.relation_types or _LABELS)
    async with session.begin():
        matches = await DocumentVersionRepository(session).match_published_reference(
            args.reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if not matches and isinstance(args.reference, str):
            matches = await _match_short_name(
                GraphRepository(session), args.reference, document_ids
            )
        if not matches:
            return {"error": "DOCUMENT_NOT_FOUND"}
        # 名称规范化后相同的几部制度多半是同一份文件被导入了多次，关系对它们是一回事：
        # 合在一起查，而不是让模型在两份一模一样的制度里为难；真正不同的制度才请模型指明
        if len({canonical_key(match.title) for match in matches}) > 1:
            return document_ambiguity(matches)
        subjects = {match.document_id for match in matches}
        allowed = set(document_ids) if document_ids is not None else None
        subject = matches[0].document_id

        graph = GraphRepository(session)
        found = [
            relation
            for relation in await graph.visible_touching(subjects, [], types)
            if (allowed is None or relation.source_document_id in allowed)
            and not (
                relation.source_document_id in subjects
                and relation.target_document_id in subjects
            )
            and (
                args.direction == "both"
                or (args.direction == "outgoing")
                == (relation.source_document_id in subjects)
            )
        ]
        found.sort(
            key=lambda item: (_PRIORITY[item.relation_type], -item.confidence, item.id)
        )
        published = await graph.published_documents(
            {
                document_id
                for relation in found
                for document_id in (
                    relation.source_document_id,
                    relation.target_document_id,
                )
                if document_id is not None
                and (allowed is None or document_id in allowed)
            }
        )
        # 同名的几份各自识别出同一条关系、或同名的几份各自做出同一条关系时，只留一条
        # （排序在前的置信度最高）；对方按规范化名称区分，未收录的按条文里写下的名称
        relations, seen = [], set()
        for relation in found:
            outgoing = relation.source_document_id in subjects
            other_id = (
                relation.target_document_id if outgoing else relation.source_document_id
            )
            other = published.get(other_id) if other_id is not None else None
            identity = (
                relation.relation_type,
                outgoing,
                canonical_key(other[0].title) if other else relation.target_key,
            )
            if identity not in seen:
                seen.add(identity)
                relations.append(relation)
        chosen = relations[:MAX_RELATIONS]
        chunk_ids = [r.evidence_chunk_id for r in chosen if r.evidence_chunk_id]
        references = {
            chunk.id: reference_from_chunk(chunk, version, document)
            for chunk, version, document in await DocumentChunkRepository(
                session
            ).published_with_context(chunk_ids)
        }

    evidence = context.add_evidence(
        [
            references[chunk_id]
            for chunk_id in dict.fromkeys(chunk_ids)
            if chunk_id in references
        ],
        excerpt_limit=_EXCERPT_LIMIT,
    )
    subject_title = matches[0].title

    items = []
    for relation in chosen:
        outgoing = relation.source_document_id in subjects
        other_id = (
            relation.target_document_id if outgoing else relation.source_document_id
        )
        other = published.get(other_id) if other_id is not None else None
        title = other[0].title if other else relation.target_title
        label = _LABELS[relation.relation_type]
        items.append(
            {
                "direction": "outgoing" if outgoing else "incoming",
                "relation": relation.relation_type,
                "statement": (
                    f"《{subject_title or '该制度'}》{label}《{title}》"
                    if outgoing
                    else f"《{title}》{label}《{subject_title or '该制度'}》"
                ),
                "counterpart": {
                    "title": title,
                    "document_id": str(other[0].id) if other else None,
                    # 范围外的制度仅保留所选条文中写明的名称。
                    "in_library": (
                        None
                        if allowed is not None
                        and other_id is not None
                        and other_id not in allowed
                        else other is not None
                    ),
                    "validity_status": other[1].validity_status if other else None,
                },
                "cited_article": relation.article,
                "mentions": relation.mentions,
                "confirmed_by_admin": relation.review_status == "confirmed",
                # 引用它支撑这条关系；只有本轮确实发给了模型的证据才给出
                "evidence_id": (
                    relation.evidence_chunk_id
                    if relation.evidence_chunk_id in context.evidence_ids
                    else None
                ),
            }
        )
    return {
        "document": {"title": subject_title, "document_id": str(subject)},
        "relations": items,
        "evidence": evidence,
        "evidence_ids": [
            chunk_id
            for chunk_id in dict.fromkeys(chunk_ids)
            if chunk_id in context.evidence_ids
        ],
        "truncated": len(relations) > len(chosen),
        "note": (
            "关系由系统从条文中识别，识别不到不代表没有关系；"
            "时效仍以 get_document_status 为准。"
        ),
    }
