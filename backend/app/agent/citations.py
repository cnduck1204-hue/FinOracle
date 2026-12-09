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
    ChatConfidence,
    ChatConfidenceLevel,
    ChatParagraph,
    ChatReference,
    ChatResponse,
    ChatSource,
    ChatStatus,
    ChatVersionCitation,
    ChatVersionMetadata,
    ChatVersionReference,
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


_HISTORICAL_QUESTION = re.compile(
    r"(?:19\d{2}|20\d{2})\s*年|历史(?:版本|时期|规定)|旧版|试行版|废止前|修订前|原办法|当时适用"
)
_HEADING_ONLY = re.compile(r"^\s*#{1,6}\s+\S[^\n]*\Z")
_SELF_DECLARED_GAP = re.compile(
    r"(?:说明与|需要说明的|资料|信息|数据)缺口|无法确认的部分|目前无法确认|无法确认(?:存在|这一说法|该说法)|本轮检索未命中|未在本库中检索到|在本库中没有对应|库中(?:暂)?未收录|库内(?:暂)?未收录|"
    r"本库(?:中)?未(?:检索到|收录)|暂未收录该制度|未检索到(?:该|相关)制度条文|缺少可核对的(?:历史版本)?条文|"
    r"无查证依据|无库内依据|工具库内没有|库内未见|未取到依据|没有查到.{0,12}条文|制度库里只有|未召回|只能确认.{0,12}(?:一条|原则性|法律层面)"
)


def _is_substantive_paragraph(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if _HEADING_ONLY.match(stripped):
        return False
    return True


def _has_self_declared_gap(paragraphs: list[ChatParagraph]) -> bool:
    return any(_SELF_DECLARED_GAP.search(p.text) for p in paragraphs)


def _is_historical_question(question: str | None, as_of: date | None = None) -> bool:
    if not question:
        return False
    today = as_of if as_of is not None else business_today()
    for year_str in re.findall(r"(19\d{2}|20\d{2})\s*年", question):
        if int(year_str) < today.year:
            return True
    return bool(
        re.search(r"历史(?:版本|时期|规定)|旧版|试行版|废止前|修订前|原办法|当时适用", question)
    )


def compute_confidence(
    status: ChatStatus,
    paragraphs: list[ChatParagraph],
    citations: list[ChatCitation],
    *,
    question: str | None = None,
) -> ChatConfidence | None:
    """基于证据覆盖度、校验完整性和条文时效计算 0-100 可信度评分。"""
    if status == "insufficient_evidence":
        return ChatConfidence(
            score=15,
            level="low",
            reasons=["当前已发布制度资料不足以支撑明确结论"],
        )
    if not citations:
        if status == "partial":
            return ChatConfidence(
                score=35,
                level="low",
                reasons=["部分内容缺少可核对的制度条文依据"],
            )
        return None

    reasons: list[str] = []
    score = 68 if status == "answered" else 58
    if status == "answered":
        reasons.append("已通过后端条文、文号与时效一致性核验")
    else:
        reasons.append("部分主张缺少可核对依据或存在未覆盖版本")

    # 证据覆盖度：带引用有效段落占比（排除纯 Markdown 标题，最多 +12，避免分段差异导致剧烈波动）
    substantive = [p for p in paragraphs if _is_substantive_paragraph(p.text)]
    if substantive:
        cited_ratio = sum(1 for p in substantive if p.citations) / len(substantive)
        score += round(cited_ratio * 12)
        if cited_ratio >= 0.8:
            reasons.append("核心段落均有可溯源的制度引用")

    # 依据充分度：多条依据交叉印证（最多 +10）
    if len(citations) >= 2:
        score += 10
        reasons.append(f"引用 {len(citations)} 条已发布制度依据交叉印证")
    else:
        score += 6
        reasons.append("引用 1 条已发布制度依据")

    # 时效质量（+10 / -5 / -10 / -25）
    statuses = {citation.version.validity_status for citation in citations}
    if "repealed" in statuses:
        if _is_historical_question(question) or "effective" in statuses:
            score -= 5
            reasons.append("所引资料包含已废止条文，已结合历史口径或现行版本核对，请注意时效范围")
        else:
            score -= 25
            reasons.append("所引资料包含已废止条文，请注意时效风险")
    elif "amended" in statuses:
        score -= 10
        reasons.append("所引资料包含已修订条文，建议核对最新版本")
    elif statuses == {"effective"}:
        score += 10
        reasons.append("所引条文均已核验为现行有效")
    else:
        reasons.append("部分引用条文时效待核验或尚未生效")

    # 混合封顶：答复正文自行声明存在关键资料缺口时，只允许保守封顶、不允许抬分
    if status == "answered" and _has_self_declared_gap(paragraphs) and score > 72:
        score = 72
        reasons.append("答复中声明存在部分资料缺口，可信度已按保守口径封顶")

    # 部分交付状态不可评为高可信，避免前端“缺少依据”提示与“高可信”标签自相矛盾
    if status == "partial" and score > 74:
        score = 74

    clamped = max(0, min(100, score))
    level: ChatConfidenceLevel = (
        "high" if clamped >= 80 else "medium" if clamped >= 55 else "low"
    )
    return ChatConfidence(score=clamped, level=level, reasons=reasons)


def insufficient() -> ChatResponse:
    return ChatResponse(
        status="insufficient_evidence",
        answer=_INSUFFICIENT,
        confidence=compute_confidence("insufficient_evidence", [], []),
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
    if version.effective_date:
        if version.validity_status == "not_yet_effective":
            if version.effective_date <= today:
                text += f"预计生效日为 {version.effective_date}（登记仍为尚未生效，与当前日期存在冲突，待核验）。"
            else:
                text += f"预计生效日为 {version.effective_date}（尚未生效，非现行有效规定）。"
        elif version.effective_date > today:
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


def _article_excerpt(source: ChatReference) -> str:
    excerpt = source.content.strip()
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

    async def load_sources(
        self, requested_ids: set[EvidenceId]
    ) -> dict[EvidenceId, ChatReference | ChatVersionReference]:
        if not requested_ids:
            return {}
        version_evidence = {
            ref: self.context.version_evidence[ref]
            for ref in requested_ids
            if isinstance(ref, str)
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
            if chunk.ingest == DEFAULT_INGEST and self._in_scope(document.id)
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
            isinstance(ref, str)
            and self.context.version_evidence[ref].kind == "status"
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
