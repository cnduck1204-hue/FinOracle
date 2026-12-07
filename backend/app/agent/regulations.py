import re
import unicodedata
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.citations import reference_from_version
from app.agent.context import ChatContext
from app.rag.parsing.text_utils import compact
from app.repositories.documents import DocumentVersionRepository
from app.repositories.graph import GraphRepository
from app.schemas.chat import ChatVersionMetadata, ChatVersionReference

MAX_DOCUMENT_MATCHES = 5
_YEAR_HINT = re.compile(r"([0-9]{4})(?:年?(?:发布|修订|修正)?版?)?")
_YEAR_IN_NUMBER = re.compile(r"(?<![0-9])([0-9]{4})(?:年|[〕\])】])")
_DECREE_NUMBER_HINT = re.compile(r"(?:第\s*[0-9]+\s*号|[〔\[]\s*[0-9]{4}\s*[〕\]]\s*第?\s*[0-9]+\s*号)")


class DocumentLookupArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ] = Field(description="制度的登记标题、文号或制度 ID")

    @field_validator("document")
    @classmethod
    def _strip_title_marks(cls, document: str) -> str:
        if document.startswith("《") and document.endswith("》"):
            document = document[1:-1].strip()
        if not document:
            raise ValueError("制度标识不能为空")
        return document

    @property
    def reference(self) -> str | UUID:
        try:
            return UUID(self.document)
        except ValueError:
            return self.document


class StatusArguments(DocumentLookupArguments):
    version_hint: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
        ]
        | None
    ) = Field(
        default=None,
        description="用户明确指定的版本发布年份或完整文号（例如 2012年版、2023年第4号）；仅询问某历史年份适用哪部制度时可省略",
    )


def document_ambiguity(documents: list[Row]) -> dict:
    return {
        "error": "DOCUMENT_AMBIGUOUS",
        "documents": [
            {
                "document_id": str(document.document_id),
                "title": document.title,
                "document_number": document.document_number,
            }
            for document in documents
        ],
    }


def _normalize(text: str) -> str:
    return compact(unicodedata.normalize("NFKC", text))


def _matches_version(version: ChatVersionMetadata, hint: str | None) -> bool:
    if hint is None:
        return True
    requested = _normalize(hint)
    number = _normalize(version.document_number or "")
    note = _normalize(version.version_note or "")
    if requested == number or requested == note:
        return True
    if number and _DECREE_NUMBER_HINT.search(requested) and requested in number:
        return True
    year = _YEAR_HINT.fullmatch(requested)
    if not year:
        return False
    if version.published_date:
        return version.published_date.year == int(year[1])
    years = set(_YEAR_IN_NUMBER.findall(number)) | set(_YEAR_IN_NUMBER.findall(note))
    return years == {year[1]}


def _hint_year(hint: str | None) -> int | None:
    if hint is None:
        return None
    match = _YEAR_HINT.fullmatch(_normalize(hint))
    return int(match[1]) if match else None


def _in_effective_period(
    predecessor: ChatVersionMetadata,
    year: int,
    *,
    replaced_on_year: int | None,
) -> bool:
    start_year = (
        predecessor.effective_date.year
        if predecessor.effective_date
        else predecessor.published_date.year
        if predecessor.published_date
        else None
    )
    if start_year is None or year < start_year:
        return False
    end_year = (
        predecessor.expiry_date.year
        if predecessor.expiry_date
        else replaced_on_year
    )
    if end_year is not None and year >= end_year:
        return False
    return True


async def get_document_status(
    args: StatusArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    repository = DocumentVersionRepository(session)
    async with session.begin():
        matches = await repository.match_published_reference(
            args.reference,
            document_ids,
            limit=None if args.version_hint else MAX_DOCUMENT_MATCHES,
        )
        if len(matches) > 1 and not args.version_hint:
            return document_ambiguity(matches)
        records = await repository.published_with_document(
            [match.version_id for match in matches]
        )
        if not records:
            return {"error": "DOCUMENT_NOT_FOUND"}
        sources = [reference_from_version(*record) for record in records]
        source_doc_ids = {source.document.id for source in sources}
        graph = GraphRepository(session)
        repeal_relations = await graph.visible_from(source_doc_ids, ["repeals"])
        allowed = set(document_ids) if document_ids is not None else None
        repealed_ids = list(
            dict.fromkeys(
                rel.target_document_id
                for rel in repeal_relations
                if rel.target_document_id is not None
                and rel.target_document_id not in source_doc_ids
                and (allowed is None or rel.target_document_id in allowed)
            )
        )
        repealed_published = (
            await graph.published_documents(repealed_ids) if repealed_ids else {}
        )
        repealed_sources: list[ChatVersionReference] = [
            reference_from_version(version, document)
            for document_id in repealed_ids
            if (pair := repealed_published.get(document_id)) is not None
            for document, version in (pair,)
        ]

    matching_versions = [
        source
        for source in sources
        if _matches_version(source.version, args.version_hint)
    ]
    if not matching_versions and args.version_hint:
        if repealed_sources:
            repealed_matching = [
                source
                for source in repealed_sources
                if _matches_version(source.version, args.version_hint)
            ]
            if not repealed_matching and (query_year := _hint_year(args.version_hint)):
                replaced_years = [
                    source.version.effective_date.year
                    for source in sources
                    if source.version.effective_date
                ]
                replaced_on_year = min(replaced_years) if replaced_years else None
                repealed_matching = [
                    source
                    for source in repealed_sources
                    if _in_effective_period(
                        source.version,
                        query_year,
                        replaced_on_year=replaced_on_year,
                    )
                ]
            if len(repealed_matching) == 1:
                matching_versions = repealed_matching
                repealed_sources = []
        if not matching_versions and (query_year := _hint_year(args.version_hint)):
            period_matching = [
                source
                for source in sources
                if source.version.effective_date is not None
                and _in_effective_period(
                    source.version,
                    query_year,
                    replaced_on_year=None,
                )
            ]
            if len(period_matching) == 1:
                matching_versions = period_matching
    if len(sources) > 1 and len(matching_versions) != 1:
        choices = {source.version.id for source in matching_versions or sources}
        return document_ambiguity(
            [match for match in matches if match.version_id in choices][
                :MAX_DOCUMENT_MATCHES
            ]
        )
    source = (matching_versions or sources)[0]
    matches_hint = bool(matching_versions) or _matches_version(
        source.version, args.version_hint
    )
    evidence = context.add_version_evidence(
        source, requested_version_found=matches_hint
    )
    evidence_list = [evidence]
    result: dict = {"evidence": evidence_list}
    if repealed_sources and source.document.id in source_doc_ids:
        repealed_items = []
        for item in repealed_sources[:MAX_DOCUMENT_MATCHES]:
            rep_ev = context.add_version_evidence(item, requested_version_found=True)
            evidence_list.append(rep_ev)
            repealed_items.append(
                {
                    "document_id": str(item.document.id),
                    "title": item.document.title,
                    "document_number": item.version.document_number,
                    "effective_date": (
                        item.version.effective_date.isoformat()
                        if item.version.effective_date
                        else None
                    ),
                    "expiry_date": (
                        item.version.expiry_date.isoformat()
                        if getattr(item.version, "expiry_date", None)
                        else None
                    ),
                    "validity_status": item.version.validity_status,
                    "evidence_id": rep_ev["id"],
                }
            )
        result["repealed_documents"] = repealed_items
    if not matches_hint:
        result["error"] = "VERSION_NOT_FOUND"
    return result
