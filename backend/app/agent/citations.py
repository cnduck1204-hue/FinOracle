import re
from collections.abc import Callable
from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import ChatContext
from app.core.exceptions import AppException
from app.db.base import business_today
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.rag import DEFAULT_INGEST
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.schemas.chat import (
    ChatChunkCitation,
    ChatCitation,
    ChatParagraph,
    ChatReference,
    ChatResponse,
    ChatSource,
    ChatVersionCitation,
    ChatVersionMetadata,
    ChatVersionReference,
    EvidenceReview,
)
from app.schemas.search import SearchDocument, SearchVersion

_INSUFFICIENT = (
    "已发布的制度资料暂不足以回答这个问题。可以补充制度名称或具体场景后再试。"
)
EvidenceId = int | str
_VALIDITY_LABELS = {
    "unknown": "时效待核验",
    "effective": "现行有效",
    "not_yet_effective": "尚未生效",
    "amended": "已修订",
    "repealed": "已废止",
}


def review_evidence(
    citations: list[ChatCitation], notes: list[str], *, as_of: date
) -> EvidenceReview:
    if not citations:
        return EvidenceReview(
            state="insufficient", notes=notes or ["本轮未取得可追溯的制度引用。"]
        )

    issues = list(dict.fromkeys(notes))
    for citation in citations:
        version = citation.version
        if version.expiry_date and version.expiry_date <= as_of:
            issue = f"登记失效日为 {version.expiry_date}，请核对适用期间。"
        elif version.effective_date and version.effective_date > as_of:
            issue = f"登记生效日为 {version.effective_date}，尚未生效。"
        elif version.validity_status != "effective":
            issue = f"登记状态为“{_VALIDITY_LABELS[version.validity_status]}”，请核对适用期间。"
        else:
            continue
        issues.append(f"[{citation.number}] {issue}")

    return EvidenceReview(
        state="needs_review" if issues else "linked",
        notes=issues,
    )


def insufficient() -> ChatResponse:
    return ChatResponse(
        status="insufficient_evidence",
        answer=_INSUFFICIENT,
        evidence_review=EvidenceReview(state="insufficient", notes=[]),
    )


def _source(
    chunk: DocumentChunk, version: DocumentVersion, document: Document
) -> ChatSource:
    return ChatSource(
        chunk_id=chunk.id,
        document=SearchDocument.model_validate(document, from_attributes=True),
        version=SearchVersion.model_validate(version, from_attributes=True),
        chapter=chunk.chapter,
        section=chunk.section,
        article=chunk.article,
        heading=chunk.heading,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
    )


def reference_from_chunk(
    chunk: DocumentChunk, version: DocumentVersion, document: Document
) -> ChatReference:
    return ChatReference(
        **_source(chunk, version, document).model_dump(), content=chunk.content
    )


def reference_from_version(
    version: DocumentVersion, document: Document
) -> ChatVersionReference:
    return ChatVersionReference(
        document=SearchDocument.model_validate(document, from_attributes=True),
        version=ChatVersionMetadata.model_validate(version, from_attributes=True),
    )


def _reference_not_found() -> AppException:
    return AppException(
        code="CHAT_REFERENCE_NOT_FOUND", message="此引用当前不可访问", status_code=404
    )


async def get_reference(chunk_id: int, session: AsyncSession) -> ChatReference:
    async with session.begin():
        rows = await DocumentChunkRepository(session).published_with_context([chunk_id])
    if rows:
        chunk, version, document = rows[0]
        if chunk.ingest == DEFAULT_INGEST and chunk.content.strip():
            return reference_from_chunk(chunk, version, document)
    raise _reference_not_found()


async def get_version_reference(
    version_id: UUID, session: AsyncSession
) -> ChatVersionReference:
    async with session.begin():
        records = await DocumentVersionRepository(session).published_with_document(
            [version_id]
        )
    if records:
        return reference_from_version(*records[0])
    raise _reference_not_found()


def _version_statement(
    source: ChatVersionReference,
    *,
    requested_version_found: bool,
    as_of: date | None = None,
) -> str:
    today = as_of if as_of is not None else business_today()
    version = source.version
    identity = version.document_number or version.version_note
    if not identity and version.published_date:
        identity = f"{version.published_date.year} 年发布版本"
    edition = f"（{identity}）" if identity else ""
    title = f"《{source.document.title}》{edition}"
    prefix = "" if requested_version_found else "已发布资料无法确认所问版本。当前收录的"
    state = _VALIDITY_LABELS[version.validity_status]
    statement = (
        "时效待核验" if version.validity_status == "unknown" else f"时效登记为{state}"
    )
    text = f"{prefix}{title}在库内{statement}。"
    if version.published_date:
        text += f"登记公布日为 {version.published_date}。"
    if version.effective_date:
        if version.validity_status == "not_yet_effective":
            if version.effective_date <= today:
                text += f"预计生效日为 {version.effective_date}（登记仍为尚未生效，与当前日期存在冲突，待核验）。"
            else:
                text += f"预计生效日为 {version.effective_date}（尚未生效，非现行有效规定）。"
        elif version.effective_date > today:
            if version.validity_status == "unknown":
                text += f"登记生效日为 {version.effective_date}（晚于当前日期，尚未生效，时效待核验，不可作为现行有效依据）。"
            else:
                text += f"登记生效日为 {version.effective_date}（晚于当前日期，与登记状态存在冲突，不可作为现行有效依据，待核验）。"
        else:
            text += f"登记生效日为 {version.effective_date}。"
    elif version.validity_status == "not_yet_effective":
        text += "尚未生效，非现行有效规定。"
    expiry_date = getattr(version, "expiry_date", None)
    if expiry_date is not None:
        if expiry_date <= today and version.validity_status != "repealed":
            text += f"登记失效日为 {expiry_date}（已届满，与登记状态存在冲突，不可作为现行有效依据，待核验）。"
        else:
            text += f"登记失效日为 {expiry_date}。"
    if version.validity_checked_at:
        text += f"最近核验日期为 {version.validity_checked_at}。"
    return text


_OCR_PAGE_FOOTER = re.compile(r"(?m)^[ \t]*[-—–][ \t]*\d{1,4}[ \t]*[-—–][ \t]*\n?")


def _article_excerpt(source: ChatReference) -> str:
    excerpt = _OCR_PAGE_FOOTER.sub("", source.content.strip()).strip()
    if len(excerpt) > 240:
        excerpt = excerpt[:240] + "…"
    return f"《{source.document.title}》{source.article or source.heading}原文摘录「{excerpt}」"


class CitationBuilder:
    def __init__(
        self,
        context: ChatContext,
        session: AsyncSession,
        document_ids: list[UUID] | None,
    ) -> None:
        self.context = context
        self.session = session
        self.allowed_documents = set(document_ids or ())
        self.citations: dict[int | UUID, ChatCitation] = {}
        self.reported_versions: set[tuple[UUID, bool]] = set()
        self.partial = False
        self.last_numbers: dict[str, int] = {}

    async def load_sources(
        self, requested_ids: set[EvidenceId]
    ) -> dict[EvidenceId, ChatReference | ChatVersionReference]:
        if not requested_ids:
            return {}
        version_evidence = {
            ref: self.context.version_evidence[ref]
            for ref in requested_ids
            if isinstance(ref, str) and ref in self.context.version_evidence
        }
        async with self.session.begin():
            rows = await DocumentChunkRepository(self.session).published_with_context(
                [ref for ref in requested_ids if isinstance(ref, int)]
            )
            versions = await DocumentVersionRepository(
                self.session
            ).published_with_document(
                list({entry.version_id for entry in version_evidence.values()})
            )
        sources: dict[EvidenceId, ChatReference | ChatVersionReference] = {
            chunk.id: reference_from_chunk(chunk, version, document)
            for chunk, version, document in rows
            if chunk.ingest == DEFAULT_INGEST
            and chunk.content.strip()
            and self._in_scope(document.id)
        }
        version_sources = {
            version.id: reference_from_version(version, document)
            for version, document in versions
            if self._in_scope(document.id)
        }
        for ref, entry in version_evidence.items():
            if entry.version_id in version_sources:
                sources[ref] = version_sources[entry.version_id]
        return sources

    def _in_scope(self, document_id: UUID) -> bool:
        return not self.allowed_documents or document_id in self.allowed_documents

    def render(
        self,
        render_text: Callable[[dict[str, int], dict[str, str]], str] | None,
        references: dict[str, EvidenceId],
        sources: dict[EvidenceId, ChatReference | ChatVersionReference],
        *,
        preserve_structure: bool = False,
        preserve_natural_version: bool = False,
    ) -> ChatParagraph | None:
        if any(ref not in sources for ref in references.values()):
            self.partial = True
            return None
        has_status_version = any(
            isinstance(ref, str) and self.context.version_evidence[ref].kind == "status"
            for ref in references.values()
        )
        new_citations = []
        numbers: dict[str, int] = {}
        versions: dict[str, str] = {}
        statements = []
        for marker, ref in references.items():
            source = sources[ref]
            number = len(self.citations) + 1
            if isinstance(source, ChatVersionReference):
                key = source.version.id
                entry = self.context.version_evidence[ref]
                requested = entry.requested_version_found
                self.reported_versions.add((key, requested))
                self.partial |= not requested
                if entry.kind == "status":
                    statement = _version_statement(
                        source,
                        requested_version_found=requested,
                        as_of=self.context.as_of,
                    )
                    versions[marker] = statement
                    statements.append(statement)
                citation = ChatVersionCitation(**source.model_dump(), number=number)
            else:
                key = source.chunk_id
                if has_status_version:
                    statements.append(_article_excerpt(source))
                citation = ChatChunkCitation(
                    **source.model_dump(exclude={"content"}), number=number
                )
            if key not in self.citations:
                self.citations[key] = citation
                new_citations.append(citation)
            numbers[marker] = self.citations[key].number
        self.last_numbers = numbers
        if not numbers:
            return None
        if render_text and preserve_natural_version:
            text = render_text(numbers, {})
        elif render_text and (preserve_structure or not versions):
            text = render_text(numbers, versions)
        else:
            text = "\n".join(statements) + "".join(
                f"[{number}]" for number in dict.fromkeys(numbers.values())
            )
        return ChatParagraph(text=text, citations=new_citations)
