import re
import unicodedata
from collections import Counter
from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator
from sqlalchemy import Row, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_chunk
from app.agent.context import MAX_EVIDENCE_CHARS, ChatContext
from app.agent.regulations import (
    MAX_DOCUMENT_MATCHES,
    DocumentLookupArguments,
    document_ambiguity,
)
from app.models.document import DocumentChunk
from app.rag import DEFAULT_INGEST
from app.rag.parsing.text_utils import chinese_number, compact
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.schemas.chat import ChatReference

_NUMBER = r"(?:[0-9]+|[零〇一二两三四五六七八九十百千]+)"
_ARTICLE_LABEL = re.compile(rf"(?:第)?({_NUMBER})(?:条(?:之({_NUMBER}))?)?")
_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_MAX_LOCATIONS = 5
_MAX_PARTS = 20
_MAX_SAME_SECTION_RELATED = 5
_MAX_MENTION_RELATED = 4
_CN_NUM = "零一二三四五六七八九"


def _int_to_chinese(n: int) -> str:
    if n <= 0 or n >= 1000:
        return str(n)
    hundreds, rem = divmod(n, 100)
    tens, ones = divmod(rem, 10)
    parts: list[str] = []
    if hundreds:
        parts.append(f"{_CN_NUM[hundreds]}百")
        if tens == 0 and ones:
            parts.append("零")
    if tens:
        if tens == 1 and not hundreds:
            parts.append("十")
        else:
            parts.append(f"{_CN_NUM[tens]}十")
    if ones:
        parts.append(_CN_NUM[ones])
    return "".join(parts)


def _article_search_variants(normalized: str) -> list[str]:
    """Return both Arabic and Chinese variants, e.g. ['第26条', '第二十六条']."""
    m = re.fullmatch(r"第(\d+)条(?:之(\d+))?", normalized)
    if not m:
        return [normalized]
    main = int(m.group(1))
    ext = int(m.group(2)) if m.group(2) else None
    cn = f"第{_int_to_chinese(main)}条" + (f"之{_int_to_chinese(ext)}" if ext else "")
    return list(dict.fromkeys([cn, normalized]))


def _number(text: str) -> int:
    digits = text.translate(_DIGITS)
    return int(digits) if digits.isdecimal() else chinese_number(text)


def article_label(text: str) -> str | None:
    match = _ARTICLE_LABEL.fullmatch(compact(unicodedata.normalize("NFKC", text)))
    if not match:
        return None
    number, suffix = match.groups()
    main = _number(number)
    extension = _number(suffix) if suffix else None
    if not main or extension == 0:
        return None
    return f"第{main}条" + (f"之{extension}" if extension is not None else "")


class ArticleArguments(DocumentLookupArguments):
    article: Annotated[str, StringConstraints(min_length=1, max_length=32)] = Field(
        description="完整条号，例如第六条、第6条之一"
    )
    start_ordinal: int | None = Field(
        default=None, gt=0, description="仅在消歧时传入候选位置返回的 start_ordinal"
    )
    include_related: bool = Field(
        default=False,
        description="同时查相邻条文及本制度内引用该条的条文",
    )

    @field_validator("article")
    @classmethod
    def _normalize_article(cls, article: str) -> str:
        label = article_label(article)
        if label is None:
            raise ValueError("请提供一个完整条号")
        return label


def _group_locations(
    locations: list[Row],
    article: str,
    row_labels: list[str | None] | None = None,
) -> list[list[Row]]:
    groups: list[list[Row]] = []
    for idx, location in enumerate(locations):
        label = (
            row_labels[idx]
            if row_labels is not None
            else article_label(location.article)
        )
        if label != article:
            continue
        if groups and location.part > 1:
            previous = groups[-1][-1]
            if (
                location.ordinal == previous.ordinal + 1
                and location.part == previous.part + 1
            ):
                groups[-1].append(location)
                continue
        groups.append([location])
    return groups


async def get_article(
    args: ArticleArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    async with session.begin():
        documents = await DocumentVersionRepository(session).match_published_reference(
            args.reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if not documents:
            return {"error": "DOCUMENT_NOT_FOUND"}
        if len(documents) > 1:
            return document_ambiguity(documents)
        repository = DocumentChunkRepository(session)
        all_locations = await repository.article_locations(documents[0].version_id)
        row_labels = [article_label(loc.article) for loc in all_locations]
        groups = _group_locations(all_locations, args.article, row_labels)
        if args.start_ordinal is not None:
            groups = [
                group for group in groups if group[0].ordinal == args.start_ordinal
            ]
        if not groups:
            return {"error": "ARTICLE_NOT_FOUND"}
        if len(groups) > 1:
            return {
                "error": "ARTICLE_AMBIGUOUS",
                "locations": [
                    {
                        "start_ordinal": group[0].ordinal,
                        "chapter": group[0].chapter,
                        "section": group[0].section,
                        "heading": group[0].heading,
                    }
                    for group in groups[:_MAX_LOCATIONS]
                ],
            }

        group = groups[0]
        ids = [location.id for location in group[:_MAX_PARTS]]
        related_meta: list[tuple[int, str]] = []
        if args.include_related:
            target_chapter = group[0].chapter
            target_section = group[0].section
            target_ord = group[0].ordinal
            seen_articles = {args.article}
            same_sec_candidates: list[tuple[Row, str]] = []
            for loc, lbl in zip(all_locations, row_labels, strict=True):
                if not lbl or lbl in seen_articles or loc.part != 1:
                    continue
                if (
                    target_section
                    and loc.chapter == target_chapter
                    and loc.section == target_section
                ) or (
                    not target_section
                    and loc.chapter == target_chapter
                    and abs(loc.ordinal - target_ord) <= 4
                ):
                    same_sec_candidates.append((loc, lbl))
            same_sec_candidates.sort(key=lambda item: (abs(item[0].ordinal - target_ord), item[0].ordinal))
            for loc, lbl in same_sec_candidates[:_MAX_SAME_SECTION_RELATED]:
                if lbl not in seen_articles:
                    seen_articles.add(lbl)
                    related_meta.append((loc.id, "同节关联"))

            variants = _article_search_variants(args.article)
            mention_stmt = (
                select(DocumentChunk.id, DocumentChunk.article)
                .where(
                    DocumentChunk.version_id == documents[0].version_id,
                    DocumentChunk.ingest == DEFAULT_INGEST,
                    DocumentChunk.id.notin_(ids),
                    or_(*(DocumentChunk.content.contains(v) for v in variants)),
                )
                .order_by(DocumentChunk.ordinal, DocumentChunk.part)
            )
            mention_count = 0
            for chunk_id, chunk_article in await session.execute(mention_stmt):
                if mention_count >= _MAX_MENTION_RELATED:
                    break
                lbl = article_label(chunk_article or "")
                if lbl and lbl in seen_articles:
                    continue
                if lbl:
                    seen_articles.add(lbl)
                related_meta.append((chunk_id, "条文引用"))
                mention_count += 1

        fetch_ids = list(dict.fromkeys([*ids, *(cid for cid, _ in related_meta)]))
        references = {
            chunk.id: reference_from_chunk(chunk, version, document)
            for chunk, version, document in await repository.published_with_context(
                fetch_ids
            )
        }
    return _article_result(
        args,
        context,
        all_locations,
        group,
        references,
        related_meta,
        row_labels=row_labels,
    )


async def get_basis_articles(
    requests: list[ArticleArguments],
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> list[dict]:
    """Batch independent exact lookups; commit evidence in the original budget order."""
    if len(requests) < 2 or any(
        a.include_related
        or a.start_ordinal is not None
        or a.document != requests[0].document
        for a in requests
    ):
        return [await get_article(a, document_ids, session, context) for a in requests]

    async with session.begin():
        documents = await DocumentVersionRepository(session).match_published_reference(
            requests[0].reference, document_ids, limit=MAX_DOCUMENT_MATCHES
        )
        if len(documents) != 1:
            error = (
                document_ambiguity(documents)
                if documents
                else {"error": "DOCUMENT_NOT_FOUND"}
            )
            return [error.copy() for _ in requests]
        repo = DocumentChunkRepository(session)
        locations = await repo.article_locations(documents[0].version_id)
        row_labels = [article_label(loc.article) for loc in locations]
        label_counts = Counter(row_labels)
        matches = [_group_locations(locations, a.article, row_labels) for a in requests]
        ids = [
            row.id
            for groups in matches
            if len(groups) == 1
            for row in groups[0][:_MAX_PARTS]
        ]
        references = {
            chunk.id: reference_from_chunk(chunk, version, document)
            for chunk, version, document in await repo.published_with_context(ids)
        }
    # An ambiguous basis is missing, never silently resolve it to the first occurrence.
    results = []
    for args, groups in zip(requests, matches, strict=True):
        if len(groups) != 1:
            results.append(
                {"error": "ARTICLE_AMBIGUOUS" if groups else "ARTICLE_NOT_FOUND"}
            )
        else:
            results.append(
                _article_result(
                    args,
                    context,
                    locations,
                    groups[0],
                    references,
                    [],
                    row_labels=row_labels,
                    label_counts=label_counts,
                )
            )
    return results


def _article_result(
    args: ArticleArguments,
    context: ChatContext,
    all_locations: list[Row],
    group: list[Row],
    references: dict[int, ChatReference],
    related_meta: list[tuple[int, str]],
    *,
    row_labels: list[str | None] | None = None,
    label_counts: Counter[str | None] | None = None,
) -> dict:
    ids = [location.id for location in group[:_MAX_PARTS]]
    if not any(chunk_id in references for chunk_id in ids):
        return {"error": "ARTICLE_NOT_FOUND"}
    fetch_ids = list(dict.fromkeys([*ids, *(cid for cid, _ in related_meta)]))
    evidence = context.add_evidence(
        [references[chunk_id] for chunk_id in fetch_ids if chunk_id in references],
        excerpt_limit=MAX_EVIDENCE_CHARS if not related_meta else 1_400,
    )
    available = [
        chunk_id
        for chunk_id in fetch_ids
        if chunk_id in references and chunk_id in context.evidence_ids
    ]
    # A section hit can be a first part, or a duplicate label in an appendix.
    # Only remember unique single-part articles actually shown in full.
    computed_labels = (
        row_labels
        if row_labels is not None
        else [article_label(row.article) for row in all_locations]
    )
    labels = label_counts if label_counts is not None else Counter(computed_labels)
    available_set = set(available)
    for row, label in zip(all_locations, computed_labels, strict=True):
        if row.id not in available_set or row.id in context.truncated_ids:
            continue
        if label and labels[label] == 1 and row.part == row.part_count == 1:
            context.article_hits[(args.document, label)] = row.id
    result: dict = {
        "evidence": evidence,
        "evidence_ids": available,
        "truncated": len([c for c in ids if c in context.evidence_ids])
        < max(len(group), group[0].part_count)
        or not context.truncated_ids.isdisjoint(ids),
    }
    if related_meta:
        result["related_articles"] = [
            {
                "article": references[cid].article,
                "chapter": references[cid].chapter,
                "section": references[cid].section,
                "relation": rel_kind,
                "evidence_id": cid,
            }
            for cid, rel_kind in related_meta
            if cid in references and cid in context.evidence_ids
        ]
    return result
