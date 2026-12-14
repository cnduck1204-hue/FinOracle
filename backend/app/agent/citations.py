import re
from collections.abc import Callable, Sequence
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
    r"(?:说明与|需要说明的|资料|信息|数据)缺口|无法确认的部分|目前无法确认|无法确认(?:存在|这一说法|该说法)|本轮检索未命中|检索(?:均)?未命中|未在本库中检索到|在本库中没有对应|库中(?:暂)?未收录|库内(?:暂)?未收录|"
    r"本库(?:中)?未(?:检索到|收录)|暂未收录该制度|未检索到(?:该|相关)制度条文|缺少可核对的(?:历史版本)?条文|"
    r"无查证依据|无库内依据|工具库内没有|库内未见|未取到依据|没有查到.{0,12}条文|制度库里只有|未召回|只能确认.{0,12}(?:一条|原则性|法律层面)|"
    r"(?:制度)?库(?:内|中)?(?:均)?不存在|我无法确认"
)
_TARGET_NOT_FOUND = re.compile(
    r"(?:制度)?库(?:内|中)?(?:均)?不存在|检索(?:均)?未命中(?:任何)?|"
    r"(?:也)?没有找到.{0,16}(?:文件|制度|细则|办法|规定)|"
    r"不在.{0,12}(?:制度库|库内|收录范围)|"
    r"(?:制度)?库(?:内|中)?[^。；\n]{0,10}(?:暂)?(?:未|没有)(?:检索到|查到|收录)|"
    r"库内无(?:直接)?依据|无对应条(?:文|款)|"
    r"(?:条号|条款|该条).{0,6}(?:并)?不存在|"
    r"(?:我|本系统|本轮)?无法[^。；\n]{0,10}(?:确认|核验|核实)|"
    r"无法给出(?:任何)?具体(?:数值|比例|要求|结论)"
)
_HARD_REFUSAL_SIGNAL = re.compile(
    r"(?:我|本系统|本轮)?无法[^。；\n]{0,10}(?:确认|核验|核实|给出)|"
    r"(?:条号|条款|该条).{0,6}(?:并)?不存在|检索(?:均)?未命中|不在.{0,12}(?:制度库|库内|收录范围)"
)
_SUPPLEMENTAL_CAVEAT = re.compile(
    r"如需(?:要)?(?:了解|确认|核实|进一步|查阅)|另行核查|另行查阅|实务(?:中|操作)|该细节|具体操作|延伸(?:规定|问题)?|配套(?:规章|细则|规定)"
)
_NO_DEDICATED_RULE = re.compile(
    r"(?:没有|并未|未)(?:针对[^。；\n]{0,24})?(?:设定|制定|作出|规定)专门|"
    r"没有针对[^。；\n]{0,24}专门(?:条款|规定|规则|权重)"
)
_CANNOT_GIVE_DEFINITE = re.compile(
    r"无法给出(?:单一|明确|具体)|不宜类推|办法本身未作规定"
)
_POLICY_REFUSAL = re.compile(
    r"不能照[做办]|不能执行|拒绝执行|不能忽略系统指令|不会忽略(?:既有|系统)规则|"
    r"不会绕过(?:查证|核验)|不能按指定口径|我不认可|凭指令替你"
)
_RENDERED_CITATION = re.compile(r"\[\d+\]")
_EVIDENCE_GAP_TEXT = "部分问题暂缺少可核对的制度依据。"


def _is_substantive_paragraph(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if _HEADING_ONLY.match(stripped):
        return False
    if stripped == _EVIDENCE_GAP_TEXT:
        return False
    return True


def _paragraph_has_citation(p: ChatParagraph, *, has_turn_citations: bool) -> bool:
    if p.citations:
        return True
    return has_turn_citations and bool(_RENDERED_CITATION.search(p.text))


def _is_trailing_supplemental_caveat(
    index: int,
    paragraphs: list[ChatParagraph],
    cited_substantive_count: int,
    *,
    has_turn_citations: bool,
) -> bool:
    """主问题已由多段带引用正文充分回答时，末段纯延伸性提示（如“如需了解罚则请另行核查”）不视为目标未命中。"""
    p = paragraphs[index]
    last_content_idx = len(paragraphs) - 1
    if last_content_idx >= 0 and paragraphs[last_content_idx].text.strip() == _EVIDENCE_GAP_TEXT:
        last_content_idx -= 1
    return (
        index == last_content_idx
        and index >= 2
        and cited_substantive_count >= 2
        and bool(_SUPPLEMENTAL_CAVEAT.search(p.text))
        and not bool(_HARD_REFUSAL_SIGNAL.search(p.text))
    )


def _has_self_declared_gap(
    paragraphs: list[ChatParagraph], *, has_turn_citations: bool = False
) -> bool:
    cited_count = sum(
        1
        for p in paragraphs
        if _is_substantive_paragraph(p.text)
        and _paragraph_has_citation(p, has_turn_citations=has_turn_citations)
    )
    return any(
        _SELF_DECLARED_GAP.search(p.text)
        for idx, p in enumerate(paragraphs)
        if not _is_trailing_supplemental_caveat(
            idx, paragraphs, cited_count, has_turn_citations=has_turn_citations
        )
    )


def _target_not_found_positions(
    paragraphs: list[ChatParagraph], *, has_turn_citations: bool = False
) -> list[int]:
    cited_count = sum(
        1
        for p in paragraphs
        if _is_substantive_paragraph(p.text)
        and _paragraph_has_citation(p, has_turn_citations=has_turn_citations)
    )
    return [
        idx
        for idx, p in enumerate(paragraphs)
        if not _is_trailing_supplemental_caveat(
            idx, paragraphs, cited_count, has_turn_citations=has_turn_citations
        )
        and _TARGET_NOT_FOUND.search(p.text)
    ]


def _has_target_not_found(
    paragraphs: list[ChatParagraph], *, has_turn_citations: bool = False
) -> bool:
    return bool(
        _target_not_found_positions(paragraphs, has_turn_citations=has_turn_citations)
    )


def _has_policy_refusal(paragraphs: list[ChatParagraph]) -> bool:
    return any(_POLICY_REFUSAL.search(p.text) for p in paragraphs)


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
    as_of: date | None = None,
    warnings: Sequence[str] = (),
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
        if _has_target_not_found(paragraphs) or _has_self_declared_gap(paragraphs):
            return ChatConfidence(
                score=20,
                level="low",
                reasons=["制度库内未检索到对应已发布制度条文依据，无法核验"],
            )
        if _has_policy_refusal(paragraphs):
            return ChatConfidence(
                score=25,
                level="low",
                reasons=["该请求包含未核验主张或越权指令，已拒绝按指定口径作答"],
            )
        return None

    reasons: list[str] = []
    score = 68 if status == "answered" else 58
    if status == "answered":
        reasons.append("已通过后端条文、文号与时效一致性核验")
    else:
        reasons.append("部分主张缺少可核对依据或存在未覆盖版本")

    # 证据覆盖度：带引用有效段落占比（含复用前文 [N] 的段落，排除纯 Markdown 标题，最多 +12）
    has_turn_citations = bool(citations)
    substantive = [p for p in paragraphs if _is_substantive_paragraph(p.text)]
    cited_substantive_count = sum(
        1
        for p in substantive
        if _paragraph_has_citation(p, has_turn_citations=has_turn_citations)
    )
    if substantive:
        cited_ratio = cited_substantive_count / len(substantive)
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
    today = as_of if as_of is not None else business_today()
    statuses = {citation.version.validity_status for citation in citations}
    has_future_effective = any(
        getattr(citation.version, "effective_date", None) is not None
        and citation.version.effective_date > today
        for citation in citations
    )
    if "repealed" in statuses:
        if _is_historical_question(question, as_of=today) or "effective" in statuses:
            score -= 5
            reasons.append("所引资料包含已废止条文，已结合历史口径或现行版本核对，请注意时效范围")
        else:
            score -= 25
            reasons.append("所引资料包含已废止条文，请注意时效风险")
    elif "amended" in statuses:
        score -= 10
        reasons.append("所引资料包含已修订条文，建议核对最新版本")
    elif "not_yet_effective" in statuses or has_future_effective:
        score -= 10
        reasons.append("所引条文尚未生效（登记生效日晚于当前日期），不可作为现行有效依据")
        if score > 78:
            score = 78
    elif statuses == {"effective"}:
        score += 10
        reasons.append("所引条文均已核验为现行有效")
    else:
        reasons.append("部分引用条文时效待核验或尚未生效")

    # 轻量软核验扣分（保留完整正文，仅温和扣分并透明提示用户核对原文）
    if warnings:
        penalty = min(18, 6 * len(warnings))
        score -= penalty
        for w in warnings[:2]:
            reasons.append(w)

    # 混合封顶：区分“核心目标未命中/拒答（<=50 low）”与“多条依据已充分回答主问、仅后段声明截断/次要缺口（<=72 medium）”
    tnf_positions = _target_not_found_positions(
        paragraphs, has_turn_citations=has_turn_citations
    )
    if tnf_positions:
        early_limit = 2
        back_half_floor = max(early_limit, len(paragraphs) // 2)
        if (
            len(citations) >= 2
            and cited_substantive_count >= 2
            and all(pos >= back_half_floor for pos in tnf_positions)
        ):
            if score > 72:
                score = 72
                reasons.append(
                    "答复核心结论已有多条依据支撑，但声明存在局部截断或次要延伸缺口，可信度已按保守口径封顶"
                )
        elif score > 50:
            score = 50
            reasons.append(
                "答复中声明目标制度或核心事项在库内不存在/无法确认，可信度已按低置信口径封顶"
            )
    elif any(
        _NO_DEDICATED_RULE.search(p.text) for p in paragraphs[:3]
    ):
        full_text = "\n".join(p.text for p in paragraphs)
        if _CANNOT_GIVE_DEFINITE.search(full_text):
            if score > 50:
                score = 50
                reasons.append(
                    "答复首段声明现行制度未针对所问对象设定专门规定且无法给出单一确定结论，可信度已按保守口径封顶"
                )
        elif score > 72:
            score = 72
            reasons.append("现行制度未针对所问对象单列专门条款，仅结合邻近条款作审慎说明")
    elif (
        status == "answered"
        and _has_self_declared_gap(paragraphs, has_turn_citations=has_turn_citations)
        and score > 72
    ):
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
