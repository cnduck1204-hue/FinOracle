import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from app.agent.articles import article_label
from app.agent.citations import (
    CitationBuilder,
    EvidenceId,
    _has_self_declared_gap,
    compute_confidence,
    insufficient,
)
from app.agent.context import ChatContext
from app.rag.parsing.text_utils import compact
from app.schemas.chat import ChatParagraph, ChatRequest, ChatResponse

_MARKER = re.compile(r"\[\[([^\[\]\n]{1,80})\]\]")
_SINGLE_MARKER = re.compile(r"(?<!\[)\[(e[0-9a-f]{16})\](?!\])")
_MIXED_MARKER = re.compile(
    r"(?<!\[)\[([^\[\]\n]{1,40}?)[，,、\s:：]+(e[0-9a-f]{16})\](?!\])"
)
_HTML_SPAN_TAG = re.compile(r"</?(?:span|ref|cite|sup)(?:\s+[^>\n]{0,120})?>", re.IGNORECASE)
_TOOL_TAG = re.compile(r"</?[|｜]{1,2}DSML")
_OPEN_MARKUP = re.compile(
    r"(?:\[\[[^\[\]\n]{0,80}\]?|\[(?:e[0-9a-f]{0,16})?"
    r"|</?(?:[|｜]{1,2}(?:D(?:S(?:M)?)?)?)?)\Z"
)
_CITATION_NUMBER = re.compile(r"(?<!\[)\[\s*\d+\s*\](?![\](])|［\s*\d+\s*］")
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)")
_VALIDITY = re.compile(
    r"现行有效|仍(?:然)?有效|继续有效|已(?:经)?(?:废止|失效|生效|施行)|尚未生效|已被废止|"
    r"(?:自|于)[^。\n]{0,25}(?:生效|起执行|施行|开始适用)|"
    r"\b(?:in force|currently effective|has been repealed|became effective|"
    r"effective (?:from|on|as of))\b",
    re.IGNORECASE,
)
_STATUS_ASSERTION = re.compile(
    r"现行有效|仍(?:然)?有效|继续有效|尚未生效|"
    r"\b(?:in force|currently effective)\b",
    re.IGNORECASE,
)
_NON_DATE_VALIDITY = re.compile(
    r"现行有效|仍(?:然)?有效|继续有效|已(?:经)?(?:废止|失效|生效|施行)|尚未生效|已被废止|"
    r"\b(?:in force|currently effective|has been repealed|became effective)\b",
    re.IGNORECASE,
)
_EFFECTIVE_DATE_CLAIM = re.compile(
    r"(?:自|于)[^。\n]{0,8}?(\d{4})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})\s*日?[^。\n]{0,6}?(?:生效|起执行|施行|开始适用)|"
    r"\beffective\s+(?:from|on|as of)\s+(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b",
    re.IGNORECASE,
)
_EXCLUSIVE = re.compile(
    r"只有[^。\n]{0,55}才|仅限|唯有[^。\n]{0,55}才|"
    r"\b(?:only if|exclusively)\b",
    re.IGNORECASE,
)
_CLAIM_MANDATORY = re.compile(r"必须|应当|严禁|不得|禁止")
_SOURCE_MANDATORY = re.compile(r"必须|应当|严禁|不得|禁止|不可|(?<![相适对])应|须")
_PERMISSIVE = re.compile(r"可以|可由|鼓励|酌情|视情况")
_ARTICLE = re.compile(
    r"第\s*[0-9零〇一二两三四五六七八九十百千]+\s*条(?:之[0-9零〇一二两三四五六七八九十百千]+)?"
)
_NEGATED_ARTICLE_CONTEXT = re.compile(
    r"未(?:查到|找到|见|收录|提及|规定|核实|证实|载明)|不(?:存在|属实|符合|支持|像|属于|成立)|"
    r"并无|查无|没有(?:该|此|对应|第|这样)|无法(?:确认|支持|核实|验证)|未经证实|无此条|并非|误传|于法无据"
)
_ECHOED_ARTICLE_PREFIX = re.compile(
    r"(?:关于|所谓|提到的?|问的?|传闻|说法|称|指)\s*[“\"「『《(（]?\s*\Z|[“\"「『]\s*\Z"
)
_POSITIVE_ARTICLE_ASSERTION = re.compile(
    r"^\s*[”\"》）)]?\s*(?:还)?(?:规定|要求|明确|指出|确立|列明|载明|写明)"
)
_SENTENCE_SPLIT = re.compile(r"[。；！？\n]+")
_DOCUMENT_NUMBER = re.compile(r"(?:第\s*\d+\s*号|[〔\[]\s*\d{4}\s*[〕\]]\s*\d+\s*号)")
_TABLE_SEPARATOR = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*")
_CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
_LIST_ITEM = re.compile(r"^(\s*(?:[-+*]|\d+[.)])\s+)")
_EVIDENCE_GAP = "部分问题暂缺少可核对的制度依据。"


_OPEN_UI_FENCE = re.compile(r"(?:^|\n) {0,3}\x60{3,}(?:ui:[a-z0-9_-]*|\nui:[a-z0-9_-]*)[\s\S]*\Z")
_BROKEN_UI_FENCE = re.compile(r"(^|\n)( {0,3}\x60{3,})[ \t]*\n(ui:[a-z0-9_-]+)[ \t]*\n")
_COMPLETE_UI_FENCE = re.compile(
    r"(?:^|\n) {0,3}(\x60{3,})ui:[a-z0-9_-]+\s*\n[\s\S]*?\n {0,3}\1[ \t]*(?=\n|\Z)"
)


def _reject_tool_protocol(text: str) -> None:
    if _TOOL_TAG.search(text):
        raise ValueError("Tool protocol in assistant text")


def split_stream_text(text: str) -> tuple[str, str]:
    """Hide internal markers and retain any unfinished marker, UI widget fence, or tool tag."""
    _reject_tool_protocol(text)
    text = _BROKEN_UI_FENCE.sub(r"\1\2\3\n", text)
    # 完整闭合的 ui:* 代码块可直接进入可见流；尚未闭合的 ui:* 块留在缓冲避免闪烁原始 JSON
    last_complete_end = 0
    for match in _COMPLETE_UI_FENCE.finditer(text):
        last_complete_end = match.end()
    open_ui = _OPEN_UI_FENCE.search(text, pos=last_complete_end)
    if open_ui:
        visible_prefix = text[: open_ui.start()]
        return (
            _HTML_SPAN_TAG.sub(
                "",
                _MIXED_MARKER.sub(
                    r"（\1）", _SINGLE_MARKER.sub("", _MARKER.sub("", visible_prefix))
                ),
            ),
            text[open_ui.start() :],
        )
    tail = _OPEN_MARKUP.search(text)
    visible = text[: tail.start()] if tail else text
    return (
        _HTML_SPAN_TAG.sub(
            "",
            _MIXED_MARKER.sub(
                r"（\1）", _SINGLE_MARKER.sub("", _MARKER.sub("", visible))
            ),
        ),
        tail[0] if tail else "",
    )


@dataclass
class TurnEvidence:
    by_original: dict[EvidenceId, str] = field(default_factory=dict)
    by_alias: dict[str, EvidenceId] = field(default_factory=dict)
    sources: dict[str, dict] = field(default_factory=dict)

    def _alias(self, original: EvidenceId) -> str:
        if original not in self.by_original:
            alias = f"e{uuid4().hex[:16]}"
            self.by_original[original] = alias
            self.by_alias[alias] = original
        return self.by_original[original]

    def record(self, result: dict) -> dict:
        if "evidence" in result:
            evidence = [
                {**source, "id": self._alias(source["id"])}
                for source in result["evidence"]
            ]
            self.sources.update({source["id"]: source for source in evidence})
            result = {**result, "evidence": evidence}
        if "evidence_ids" in result:
            result = {
                **result,
                "evidence_ids": [
                    self._alias(original) for original in result["evidence_ids"]
                ],
            }
        if "relations" in result:
            # 关系条目指向支撑它的证据：同样只暴露本轮的不透明标记，不暴露内部切片 ID
            result = {
                **result,
                "relations": [
                    {**item, "evidence_id": self._alias(item["evidence_id"])}
                    if item.get("evidence_id") is not None
                    else item
                    for item in result["relations"]
                ],
            }
        if "related_articles" in result:
            result = {
                **result,
                "related_articles": [
                    {**item, "evidence_id": self._alias(item["evidence_id"])}
                    if item.get("evidence_id") is not None
                    else item
                    for item in result["related_articles"]
                ],
            }
        if "repealed_documents" in result:
            result = {
                **result,
                "repealed_documents": [
                    {**item, "evidence_id": self._alias(item["evidence_id"])}
                    if item.get("evidence_id") is not None
                    else item
                    for item in result["repealed_documents"]
                ],
            }
        if result.get("version_evidence") is not None:
            ve = result["version_evidence"]
            aliased = {**ve, "id": self._alias(ve["id"])}
            self.sources[aliased["id"]] = aliased
            result = {**result, "version_evidence": aliased}
        if result.get("version_evidence_id") is not None:
            result = {
                **result,
                "version_evidence_id": self._alias(result["version_evidence_id"]),
            }
        return result


@dataclass(frozen=True)
class CandidateBlock:
    markdown: str
    evidence_ids: tuple[str, ...]

    @property
    def is_table(self) -> bool:
        lines = self.markdown.splitlines()
        return len(lines) > 1 and _TABLE_SEPARATOR.fullmatch(lines[1]) is not None

    @property
    def preserves_structure(self) -> bool:
        return self.is_table or _LIST_ITEM.match(self.markdown) is not None

    def render(self, numbers: dict[str, int], versions: dict[str, str]) -> str:
        def number(text: str) -> str:
            return _MARKER.sub(lambda match: f"[{numbers[match[1]]}]", text)

        used_versions: set[str] = set()

        def version_text(text: str) -> str:
            markers = dict.fromkeys(
                _MARKER.findall(_prose(text, lambda value: value, keep_code=False))
            )
            parts = []
            for marker in markers:
                if marker in versions and marker not in used_versions:
                    used_versions.add(marker)
                    parts.append(f"{versions[marker]}[{numbers[marker]}]")
            return " ".join(parts)

        def table_cell(cell: str) -> str:
            if statement := version_text(cell):
                return " " + statement.replace("|", r"\|") + " "
            return _prose(cell, number)

        if not versions:
            return _prose(self.markdown, number)
        table = self.is_table
        lines = []
        for line in self.markdown.splitlines():
            if table:
                lines.append(
                    "|".join(table_cell(cell) for cell in _CELL_SEPARATOR.split(line))
                )
            elif (item := _LIST_ITEM.match(line)) and (statement := version_text(line)):
                lines.append(item[1] + statement)
            else:
                lines.append(_prose(line, number))
        return "\n".join(lines)


def _markdown_blocks(text: str) -> list[str]:
    blocks, lines = [], []
    fence = ""
    for line in text.strip("\r\n").splitlines():
        if match := _FENCE.match(line):
            mark = match[1]
            if not fence:
                if lines:
                    blocks.append("\n".join(lines))
                    lines = []
                fence = mark
            elif (
                mark[0] == fence[0]
                and len(mark) >= len(fence)
                and not line[match.end() :].strip()
            ):
                fence = ""
                lines.append(line)
                blocks.append("\n".join(lines))
                lines = []
                continue
        if not line.strip() and not fence:
            if lines:
                blocks.append("\n".join(lines))
                lines = []
        else:
            lines.append(line)
    if fence:
        raise ValueError("Incomplete Markdown fence")
    if lines:
        blocks.append("\n".join(lines))
    return blocks


def _prose(
    markdown: str, transform: Callable[[str], str], *, keep_code: bool = True
) -> str:
    if _FENCE.match(markdown):
        return markdown if keep_code else ""
    offset = 0
    parts = []
    for span in _INLINE_CODE.finditer(markdown):
        parts.append(transform(markdown[offset : span.start()]))
        if keep_code:
            parts.append(span[0])
        offset = span.end()
    parts.append(transform(markdown[offset:]))
    return "".join(parts)


def _normalize_markers(prose: str) -> str:
    cleaned = _HTML_SPAN_TAG.sub("", prose)
    cleaned = _MIXED_MARKER.sub(r"（\1）[[\2]]", cleaned)
    return _SINGLE_MARKER.sub(r"[[\1]]", _CITATION_NUMBER.sub("", cleaned))


def _is_negated_article_mention(claim: str, match: re.Match[str]) -> bool:
    """Allow mentioning a non-existent article only when explicitly refuting/denying it.

    Handles both direct negation ("未查到第300条") and topic-echoed rebuttals
    ("关于“第99条规定直接吊销牌照”：现行制度并无此条…"), while still blocking
    unquoted positive hallucinated assertions ("第99条规定直接吊销牌照").
    """
    prefix_window = claim[max(0, match.start() - 16) : match.start()]
    is_echoed_topic = bool(_ECHOED_ARTICLE_PREFIX.search(prefix_window))
    if not is_echoed_topic and _POSITIVE_ARTICLE_ASSERTION.match(
        claim[match.end() : match.end() + 16]
    ):
        return False
    pos = match.start()
    start = 0
    for sep in _SENTENCE_SPLIT.finditer(claim):
        if sep.end() <= pos:
            start = sep.end()
        elif sep.start() >= pos:
            sentence = claim[start : sep.start()]
            return bool(_NEGATED_ARTICLE_CONTEXT.search(sentence))
    return bool(_NEGATED_ARTICLE_CONTEXT.search(claim[start:]))


def _candidate_blocks(
    text: str, evidence: TurnEvidence
) -> tuple[list[CandidateBlock], bool]:
    if not isinstance(text, str) or not text.strip() or len(text) > 16_000:
        raise ValueError("Invalid assistant message")
    if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
        raise ValueError("Unexpected control character in assistant message")
    _reject_tool_protocol(text)
    text = _BROKEN_UI_FENCE.sub(r"\1\2\3\n", text)
    blocks = []
    rejected = False
    table_index = None
    for index, markdown in enumerate(_markdown_blocks(text)):
        markers = []
        malformed = False

        def remove_markers(prose: str) -> str:
            nonlocal malformed
            markers.extend(_MARKER.findall(prose))
            cleaned = _MARKER.sub("", prose)
            malformed |= "[[e" in cleaned
            return cleaned

        markdown = _prose(markdown, _normalize_markers)
        has_body = bool(_prose(markdown, remove_markers).strip())
        ids = tuple(dict.fromkeys(markers))
        version_placeholder = False
        if not has_body and ids:
            versions = sum(
                "requested_version_found" in evidence.sources.get(marker, {})
                for marker in ids
            )
            version_placeholder = versions == len(ids)
            if versions == 0 and table_index == index - 1:
                table = blocks.pop()
                markdown = f"{table.markdown}\n\n{markdown}"
                ids = tuple(dict.fromkeys((*table.evidence_ids, *ids)))
                has_body = True
        if (
            (not has_body and not version_placeholder)
            or malformed
            or len(ids) > 20
            or any(marker not in evidence.sources for marker in ids)
        ):
            rejected = True
            continue
        block = CandidateBlock(markdown, ids)
        blocks.append(block)
        if block.is_table:
            table_index = index
    return blocks, rejected


_REPEALED_CLAIM = re.compile(r"已(?:经)?(?:废止|失效)|已被废止|\bhas been repealed\b", re.IGNORECASE)
_NOT_YET_EFFECTIVE_CLAIM = re.compile(r"尚未生效")
_HEADING_LINE = re.compile(r"^\s*(#{1,6})\s+\S[^\n]*\Z")
_DANGLING_LEAD_IN = re.compile(r"^[^\n]{1,45}[：:]\s*\Z")


def _version_prose_consistent(block: CandidateBlock, evidence: TurnEvidence) -> bool:
    """检查引用了版本证据的自然段落是否与数据库登记状态一致，无冲突时保留自然表达。"""
    if block.preserves_structure:
        return False
    version_sources = [
        evidence.sources[marker]
        for marker in block.evidence_ids
        if "requested_version_found" in evidence.sources.get(marker, {})
    ]
    if not version_sources:
        return False
    if any(not source.get("requested_version_found") for source in version_sources):
        return False
    plain = _MARKER.sub("", block.markdown).strip()
    if not plain:
        return False
    if any(
        source.get("document") and str(source["document"]) not in plain
        for source in version_sources
    ):
        return False
    statuses = {source.get("validity_status") for source in version_sources}
    claims_effective = bool(
        re.search(r"现行有效|仍(?:然)?有效|继续有效", plain)
    )
    claims_repealed = bool(_REPEALED_CLAIM.search(plain))
    if claims_effective and "effective" not in statuses:
        return False
    if claims_effective and not claims_repealed and not (statuses <= {"effective"}):
        return False
    if claims_repealed and "repealed" not in statuses:
        return False
    if "unknown" in statuses and (claims_effective or claims_repealed):
        return False
    return True
def _strip_orphan_headings(paragraphs: list[ChatParagraph]) -> list[ChatParagraph]:
    """移除因段落过滤而悬空的纯 Markdown 标题，避免交付残缺空小节。"""
    cleaned: list[ChatParagraph] = []
    for paragraph in paragraphs:
        current = _HEADING_LINE.match(paragraph.text.strip())
        if current:
            level = len(current.group(1))
            while cleaned:
                prev = _HEADING_LINE.match(cleaned[-1].text.strip())
                if prev and len(prev.group(1)) >= level:
                    cleaned.pop()
                else:
                    break
        cleaned.append(paragraph)
    while cleaned and _HEADING_LINE.match(cleaned[-1].text.strip()):
        cleaned.pop()
    return cleaned


def _matches_effective_date_metadata(claim: str, sources: list[dict]) -> bool:
    if _NON_DATE_VALIDITY.search(claim):
        return False
    matches = list(_EFFECTIVE_DATE_CLAIM.finditer(claim))
    if not matches:
        return False
    known_dates = {
        str(source["effective_date"])
        for source in sources
        if source.get("effective_date")
    }
    if not known_dates:
        return False
    for match in matches:
        year = match.group(1) or match.group(4)
        month = match.group(2) or match.group(5)
        day = match.group(3) or match.group(6)
        if not (year and month and day):
            return False
        formatted = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        if formatted not in known_dates:
            return False
    return True


def _validity_supported(claim: str, sources: list[dict]) -> bool:
    if any("requested_version_found" in source for source in sources):
        return True
    if _NOT_YET_EFFECTIVE_CLAIM.search(claim) and any(
        source.get("validity_status") == "not_yet_effective" for source in sources
    ):
        remaining = _NOT_YET_EFFECTIVE_CLAIM.sub("", claim)
        if not _STATUS_ASSERTION.search(remaining):
            return True
    if _STATUS_ASSERTION.search(claim):
        return False
    if any(_VALIDITY.search(source.get("content", "")) for source in sources):
        return True
    if _REPEALED_CLAIM.search(claim) and any(
        source.get("validity_status") == "repealed" for source in sources
    ):
        return True
    return _matches_effective_date_metadata(claim, sources)


def _rejection_reason(block: CandidateBlock, evidence: TurnEvidence) -> str | None:
    table = block.is_table
    structured = block.preserves_structure
    for line in block.markdown.splitlines():
        prose = _prose(line, lambda value: value, keep_code=False)
        markers = _MARKER.findall(prose)
        attached = [evidence.sources[marker] for marker in markers]
        claim = unicodedata.normalize("NFKC", _MARKER.sub("", prose))
        # A table or list can use distinct evidence on each line. An attached
        # version in a different row cannot support this line's validity claim.
        sources = attached or [
            evidence.sources[marker] for marker in block.evidence_ids
        ]
        validity_sources = (
            attached
            if (structured and (_STATUS_ASSERTION.search(claim) or attached))
            else sources
        )
        if _VALIDITY.search(claim) and not _validity_supported(claim, validity_sources):
            return f"validity_unsupported:{claim[:80]}"
        if table and any(
            _VALIDITY.search(cell)
            and not _validity_supported(
                cell,
                [evidence.sources[marker] for marker in _MARKER.findall(cell)]
                or ([] if _STATUS_ASSERTION.search(cell) else sources),
            )
            for cell in _CELL_SEPARATOR.split(prose)
        ):
            return f"table_validity_unsupported:{claim[:80]}"
        excerpts = [source.get("content", "") for source in sources]
        if _EXCLUSIVE.search(claim) and not any(
            _EXCLUSIVE.search(excerpt) for excerpt in excerpts
        ):
            return f"exclusive_unsupported:{claim[:80]}"
        text_excerpts = [
            source.get("content", "")
            for source in sources
            if "requested_version_found" not in source and source.get("content", "").strip()
        ]
        if (
            text_excerpts
            and _CLAIM_MANDATORY.search(claim)
            and any(_PERMISSIVE.search(excerpt) for excerpt in text_excerpts)
            and not any(_SOURCE_MANDATORY.search(excerpt) for excerpt in text_excerpts)
        ):
            return f"obligation_reversal:{claim[:80]}"
        articles = {
            article_label(label)
            for source, excerpt in zip(sources, excerpts, strict=True)
            for label in _ARTICLE.findall(
                excerpt
                + "\n"
                + source.get("article", "")
                + "\n"
                + "\n".join(source.get("diff_articles", ()))
            )
        }
        for match in _ARTICLE.finditer(claim):
            if article_label(match.group(0)) not in articles and not _is_negated_article_mention(
                claim, match
            ):
                return f"unbacked_article:{match.group(0)}"
        numbers = compact(
            unicodedata.normalize(
                "NFKC",
                "\n".join(
                    (source.get("document_number") or "") + "\n" + excerpt
                    for source, excerpt in zip(sources, excerpts, strict=True)
                ),
            )
        )
        for number in _DOCUMENT_NUMBER.findall(claim):
            if compact(number) not in numbers:
                return f"unbacked_document_number:{number}"
    return None


def _matches_source(block: CandidateBlock, evidence: TurnEvidence) -> bool:
    reason = _rejection_reason(block, evidence)
    if reason is not None:
        logger.info("chat_delivery_block_rejected reason=%s", reason)
        return False
    return True


def _pop_dangling_lead_in(paragraphs: list[ChatParagraph]) -> None:
    """移除因后续正文块被校验丢弃而悬空的短引导句（如“需要说明的几点：”）。"""
    while paragraphs:
        last = paragraphs[-1]
        stripped = last.text.strip()
        if not last.citations and _DANGLING_LEAD_IN.match(stripped) and not _HEADING_LINE.match(stripped):
            paragraphs.pop()
        else:
            break


async def deliver(
    text: str,
    request: ChatRequest,
    context: ChatContext,
    evidence: TurnEvidence,
    session: AsyncSession,
) -> tuple[list[ChatParagraph], ChatResponse]:
    blocks, missing = _candidate_blocks(text, evidence)
    citations = CitationBuilder(context, session, request.document_ids)
    matched_version_ids = {
        entry.version_id
        for entry in context.version_evidence.values()
        if entry.requested_version_found
    }
    fallback_editions = {
        ref
        for ref, entry in context.version_evidence.items()
        if not entry.requested_version_found
        and entry.version_id not in matched_version_ids
    }
    source_ids = fallback_editions | {
        evidence.by_alias[marker] for block in blocks for marker in block.evidence_ids
    }
    sources = await citations.load_sources(source_ids)
    paragraphs = []
    for block in blocks:
        if not block.evidence_ids:
            paragraphs.append(ChatParagraph(text=block.markdown, citations=[]))
            continue
        if not _matches_source(block, evidence):
            missing = True
            _pop_dangling_lead_in(paragraphs)
            continue
        ids = {marker: evidence.by_alias[marker] for marker in block.evidence_ids}
        if paragraph := citations.render(
            block.render,
            ids,
            sources,
            preserve_structure=block.preserves_structure,
            preserve_natural_version=_version_prose_consistent(block, evidence),
        ):
            if not paragraph.citations and any(
                paragraph.text == prior.text for prior in paragraphs
            ):
                continue
            paragraphs.append(paragraph)
        else:
            _pop_dangling_lead_in(paragraphs)

    for ref in sorted(fallback_editions):
        entry = context.version_evidence[ref]
        if (entry.version_id, False) in citations.reported_versions:
            continue
        if paragraph := citations.render(None, {ref: ref}, sources):
            paragraphs.append(paragraph)
    paragraphs = _strip_orphan_headings(paragraphs)
    if not paragraphs:
        return [], insufficient()
    if (missing or citations.partial) and not _has_self_declared_gap(paragraphs):
        paragraphs.append(ChatParagraph(text=_EVIDENCE_GAP, citations=[]))
    status = "partial" if missing or citations.partial else "answered"
    delivered_citations = list(citations.citations.values())
    return paragraphs, ChatResponse(
        status=status,
        answer="\n\n".join(paragraph.text for paragraph in paragraphs),
        citations=delivered_citations,
        confidence=compute_confidence(
            status, paragraphs, delivered_citations, question=request.question
        ),
    )
