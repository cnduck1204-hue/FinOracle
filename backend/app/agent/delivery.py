import json
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import article_label
from app.agent.citations import (
    CitationBuilder,
    EvidenceId,
    _has_self_declared_gap,
    compute_confidence,
    insufficient,
)
from app.agent.context import ChatContext
from app.db.base import business_today
from app.rag.parsing.text_utils import compact
from app.schemas.chat import ChatParagraph, ChatRequest, ChatResponse

logger = logging.getLogger(__name__)

_MARKER = re.compile(r"\[\[([^\[\]\n]{1,80})\]\]")
_STRAY_OPEN_MARKER = re.compile(r"\[\[e[0-9a-f]{0,20}[^\s\n\[\]（）()，。；、]*", re.IGNORECASE)
_CODE_WRAPPED_MARKER = re.compile(r"\x60\s*(\[\[e[0-9a-f]{16}\]\])\s*\x60")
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
_EXCLUSIVE_THRESHOLD_CLAIM = re.compile(
    r"(?:只有|唯有)[\s*“\"「]*(?:逾期|本金|利息|收益)?[\s*“\"「]*(?:超过|未超过|达到|满|大于|小于|低于|高于|不少于|不低于|不超过|在?\s*(?:\d|[一二三两四五六七八九十百千])+)|"
    r"仅限(?:于)?[\s*“\"「]*(?:\d|[一二三两四五六七八九十百千])+(?:\s*(?:天|日|个?月|年|%|个百分点|亿元|万元))(?:以?内|以下|以上)?"
)
_SOURCE_THRESHOLD = re.compile(
    r"超过|以上|以下|以内|之内|天内|日内|月内|年内|不低于|不得低于|不超过|不得超过|达到|满\s*(?:\d|[一二三两四五六七八九十百千])"
)
_SOURCE_PROHIBITION_EXCEPTION = re.compile(
    r"(?:不得|禁止)[^。]{0,160}(?:但是|但(?![是有])|除外|确有必要)|"
    r"但是[^。]{0,100}(?:可以|除外|不受)"
)
_EXCLUSIVE_CLAUSE_SCOPE = re.compile(
    r"仅限(?:于)?[\s*“\"「]*(?:本条|该条|第一款|第二款|第三款|前款|本款|该项|上述(?:情形|范围)|法定例外|"
    r"第\s*[0-9一二两三四五六七八九十]+(?:\s*条)?\s*第?\s*[0-9一二两三四五六七八九十]+(?:款|项))"
)
_CONTRACT_VALIDITY = re.compile(
    r"(?:保险)?(?:合同|保单|协议|约定)[^。；，,\n]{0,14}(?:仍(?:然)?有效|继续有效|无效|有效)"
)
_QUOTED_PHRASE = re.compile(r"[“\"「『][^”\"」』\n]{1,24}[”\"」』]")
_NEGATED_MANDATORY = re.compile(
    r"(?:并非|不是|不能|不得|切勿|不宜|不应|不要|未设定|未要求)[^。；，,\n]{0,24}(?:必须|应当|严禁|不得|禁止|强制)"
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
    text = _CODE_WRAPPED_MARKER.sub(r"\1", text)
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
        if "changes" in result:
            result = {
                **result,
                "changes": [
                    {**item, "evidence_id": self._alias(item["evidence_id"])}
                    if item.get("evidence_id") is not None
                    else item
                    for item in result["changes"]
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
    def is_ui_widget(self) -> bool:
        return bool(_COMPLETE_UI_FENCE.match(self.markdown))

    @property
    def preserves_structure(self) -> bool:
        return (
            self.is_ui_widget
            or self.is_table
            or _LIST_ITEM.match(self.markdown) is not None
        )

    def render(self, numbers: dict[str, int], versions: dict[str, str]) -> str:
        def number(text: str) -> str:
            return _MARKER.sub(lambda match: f"[{numbers[match[1]]}]", text)

        if self.is_ui_widget:
            return number(self.markdown)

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
        first_line = lines[0].strip() if lines else ""
        if re.match(r"^ {0,3}\x60{3,}ui:", first_line, re.IGNORECASE):
            logger.info("chat_delivery_unclosed_ui_fence_dropped")
        else:
            lines.append(fence)
            blocks.append("\n".join(lines))
    elif lines:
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


def _bind_ui_widget_evidence(
    markdown: str, evidence: TurnEvidence
) -> tuple[str, tuple[str, ...]]:
    """Bind citations for ui:* widget blocks (explicit [[e...]] markers or checklist basis articles)."""
    if not _COMPLETE_UI_FENCE.match(markdown):
        return markdown, ()
    lines = markdown.splitlines()
    if len(lines) < 3:
        return markdown, ()
    header = lines[0].strip()
    body = "\n".join(lines[1:-1]).strip()
    matched_ids: list[str] = []

    # 1. Explicit [[e...]] markers anywhere inside the widget block
    for marker in _MARKER.findall(markdown):
        if marker in evidence.sources and marker not in matched_ids:
            matched_ids.append(marker)

    # 2. Match article labels in ui:* widget payload fields against turn evidence
    if any(
        tag in header.lower()
        for tag in (
            "ui:checklist",
            "ui:quiz",
            "ui:doc-card",
            "ui:relation-cards",
            "ui:version-diff",
            "ui:tier-list",
            "ui:metric-cards",
            "ui:comparison",
            "ui:timeline",
            "ui:chart",
            "ui:evidence-matrix",
        )
    ):
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            if "ui:version-diff" in header.lower():
                doc_name = payload.get("document")
                for alias, source in evidence.sources.items():
                    if "requested_version_found" in source and (
                        not doc_name or source.get("document") == doc_name
                    ):
                        if alias not in matched_ids:
                            matched_ids.append(alias)
                            if len(matched_ids) >= 20:
                                break
            basis_texts: list[str] = []
            for top_field in ("title", "note", "takeaway"):
                val = payload.get(top_field)
                if isinstance(val, str) and val.strip():
                    basis_texts.append(val)
            for key in ("items", "questions", "events", "rows", "thresholds"):
                entries = payload.get(key)
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    for field_name in ("basis", "note", "article", "sub", "desc", "label"):
                        val = entry.get(field_name)
                        if isinstance(val, str) and val.strip():
                            basis_texts.append(val)
                    articles_val = entry.get("articles")
                    if isinstance(articles_val, list):
                        basis_texts.extend(
                            a for a in articles_val if isinstance(a, str) and a.strip()
                        )
            if basis_texts:
                by_article: dict[str, str] = {}
                for alias, source in evidence.sources.items():
                    if "requested_version_found" in source:
                        continue
                    art = source.get("article") or ""
                    if art:
                        by_article.setdefault(article_label(art), alias)
                for text_val in basis_texts:
                    for art_match in _ARTICLE.findall(text_val):
                        alias = by_article.get(article_label(art_match))
                        if alias and alias not in matched_ids:
                            matched_ids.append(alias)
                            if len(matched_ids) >= 20:
                                break
                    if len(matched_ids) >= 20:
                        break

    return markdown, tuple(matched_ids[:20])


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
        if _COMPLETE_UI_FENCE.match(markdown):
            markdown, widget_ids = _bind_ui_widget_evidence(markdown, evidence)
            blocks.append(CandidateBlock(markdown, widget_ids))
            continue
        markers = []
        malformed = False

        def remove_markers(prose: str) -> str:
            nonlocal malformed
            markers.extend(_MARKER.findall(prose))
            cleaned = _MARKER.sub("", prose)
            malformed |= "[[e" in cleaned
            return _STRAY_OPEN_MARKER.sub("", cleaned)

        markdown = _CODE_WRAPPED_MARKER.sub(r"\1", markdown)
        markdown = _prose(markdown, _normalize_markers)
        has_body = bool(_prose(markdown, remove_markers).strip())
        raw_ids = tuple(dict.fromkeys(markers))
        valid_ids = tuple(m for m in raw_ids if m in evidence.sources)
        invalid_ids = tuple(m for m in raw_ids if m not in evidence.sources)

        # 纯伪造引用（整段仅含库内不存在的标记，无任何真实依据）仍严格拒绝；
        # 若段落已有真实依据、仅混入拼写瑕疵/未闭合残片或超出 20 条上限，仅剥离无效标记并保留连贯正文。
        if invalid_ids and not valid_ids:
            if not has_body and table_index == index - 1 and blocks:
                blocks.pop()
            rejected = True
            continue

        kept_ids = valid_ids[:20]
        if invalid_ids or malformed or len(valid_ids) > 20:
            kept_set = set(kept_ids)

            def strip_unkept(prose: str) -> str:
                cleaned = _MARKER.sub(
                    lambda match: match[0] if match[1] in kept_set else "",
                    prose,
                )
                return _STRAY_OPEN_MARKER.sub("", cleaned)

            markdown = _prose(markdown, strip_unkept)
            logger.info(
                "chat_delivery_stray_marker_cleaned invalid=%d malformed=%s truncated=%s",
                len(invalid_ids),
                malformed,
                len(valid_ids) > 20,
            )

        ids = kept_ids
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
                ids = tuple(dict.fromkeys((*table.evidence_ids, *ids)))[:20]
                has_body = True
        if not has_body and not version_placeholder:
            if raw_ids or malformed:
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


def _is_future_effective_source(source: dict) -> bool:
    raw = source.get("effective_date")
    if not raw:
        return False
    try:
        eff = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return False
    return eff > business_today()


def _validity_supported(claim: str, sources: list[dict]) -> bool:
    if any("requested_version_found" in source for source in sources):
        return True
    if _NOT_YET_EFFECTIVE_CLAIM.search(claim) and any(
        source.get("validity_status") == "not_yet_effective"
        or _is_future_effective_source(source)
        for source in sources
    ):
        remaining = _NOT_YET_EFFECTIVE_CLAIM.sub("", claim)
        if not _STATUS_ASSERTION.search(remaining):
            return True
    claim_for_status = claim
    if "继续有效" in claim_for_status and any(
        "继续有效" in (source.get("content") or "") for source in sources
    ):
        claim_for_status = claim_for_status.replace("继续有效", "")
    if _STATUS_ASSERTION.search(claim_for_status):
        return False
    if any(_VALIDITY.search(source.get("content", "")) for source in sources):
        return True
    if _REPEALED_CLAIM.search(claim) and any(
        source.get("validity_status") == "repealed" for source in sources
    ):
        return True
    return _matches_effective_date_metadata(claim, sources)


_GUARDED_ARTICLE_WIDGETS = frozenset(
    {"ui:metric-cards", "ui:doc-card", "ui:relation-cards", "ui:chart"}
)
# ui:version-diff 由 compare_document_versions 工具确定性产出，天然含旧版文号/令号，不纳入单版文号拦截
_GUARDED_DOCNUM_WIDGETS = frozenset(
    {"ui:metric-cards", "ui:doc-card", "ui:relation-cards"}
)


def _iter_json_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_iter_json_strings(item))
        return out
    if isinstance(value, dict):
        out = []
        for item in value.values():
            out.extend(_iter_json_strings(item))
        return out
    return []


def _ui_widget_rejection_reason(
    block: CandidateBlock, evidence: TurnEvidence
) -> str | None:
    """对高风险事实类 ui:* 组件执行条号、文号与证据覆盖一致性守卫，防止卡片绕过正文校验。"""
    lines = block.markdown.splitlines()
    if len(lines) < 3:
        return None
    header = lines[0].strip().lstrip("`").strip().lower()
    body = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None

    if header == "ui:evidence-matrix":
        rows = payload.get("rows")
        if isinstance(rows, list) and not evidence.sources:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cells = row.get("cells")
                if not isinstance(cells, list):
                    continue
                for cell in cells:
                    if isinstance(cell, dict) and cell.get("status") == "supported":
                        return "widget_evidence_matrix_supported_without_evidence"
        return None

    if header not in _GUARDED_ARTICLE_WIDGETS and header not in _GUARDED_DOCNUM_WIDGETS:
        return None

    all_sources = list(evidence.sources.values())
    strings = _iter_json_strings(payload)
    joined = unicodedata.normalize("NFKC", "\n".join(strings))

    if header in _GUARDED_DOCNUM_WIDGETS:
        doc_numbers = _DOCUMENT_NUMBER.findall(joined)
        if doc_numbers:
            known_numbers = compact(
                unicodedata.normalize(
                    "NFKC",
                    "\n".join(
                        (s.get("document_number") or "") + "\n" + (s.get("content") or "")
                        for s in all_sources
                    ),
                )
            )
            for number in doc_numbers:
                if compact(number) not in known_numbers:
                    return f"widget_unbacked_document_number:{number}"

    if header in _GUARDED_ARTICLE_WIDGETS:
        mentioned_articles = _ARTICLE.findall(joined)
        if mentioned_articles:
            known_articles = {
                article_label(label)
                for s in all_sources
                for label in _ARTICLE.findall(
                    (s.get("content") or "")
                    + "\n"
                    + (s.get("article") or "")
                    + "\n"
                    + "\n".join(s.get("diff_articles", ()))
                )
            }
            for art in mentioned_articles:
                if article_label(art) not in known_articles:
                    return f"widget_unbacked_article:{art}"

    return None


def _soft_audit_warnings(block: CandidateBlock, evidence: TurnEvidence) -> list[str]:
    """轻量软核验（对标网页版 GPT 体验）：不删除正文段落，仅识别高精度风险信号用于温和扣分与提示。

    跨整轮 evidence.sources 统一比对条号与文号，避免跨段/跨条引用触发误报；
    不再对排他词（只有/仅限）或自然语言时效表述做脆性正则拦截。
    """
    if block.is_ui_widget:
        return []
    all_turn_sources = list(evidence.sources.values())
    if not all_turn_sources:
        return []

    turn_articles = {
        article_label(label)
        for src in all_turn_sources
        for label in _ARTICLE.findall(
            (src.get("content") or "")
            + "\n"
            + (src.get("article") or "")
            + "\n"
            + "\n".join(src.get("diff_articles", ()))
        )
    }
    turn_numbers = compact(
        unicodedata.normalize(
            "NFKC",
            "\n".join(
                (src.get("document_number") or "") + "\n" + (src.get("content") or "")
                for src in all_turn_sources
            ),
        )
    )

    warnings: list[str] = []
    seen_codes: set[str] = set()
    for line in block.markdown.splitlines():
        prose = _prose(line, lambda value: value, keep_code=False)
        markers = _MARKER.findall(prose)
        attached = [evidence.sources[m] for m in markers if m in evidence.sources]
        sources = attached or [
            evidence.sources[m] for m in block.evidence_ids if m in evidence.sources
        ]
        claim = unicodedata.normalize("NFKC", _MARKER.sub("", prose))

        for match in _ARTICLE.finditer(claim):
            art = article_label(match.group(0))
            if art not in turn_articles and not _is_negated_article_mention(claim, match):
                code = f"unbacked_article:{match.group(0)}"
                if code not in seen_codes:
                    seen_codes.add(code)
                    warnings.append(f"文中提及的“{match.group(0)}”未在本轮检索原文中直接命中，建议核对原文")

        for number in _DOCUMENT_NUMBER.findall(claim):
            if compact(number) not in turn_numbers:
                code = f"unbacked_document_number:{number}"
                if code not in seen_codes:
                    seen_codes.add(code)
                    warnings.append(f"文中提及的文号“{number}”未在本轮检索原文中直接命中，建议核对原文")

        text_excerpts = [
            src.get("content", "")
            for src in sources
            if "requested_version_found" not in src and src.get("content", "").strip()
        ]
        claim_for_obligation = _NEGATED_MANDATORY.sub("", _QUOTED_PHRASE.sub("", claim))
        if (
            text_excerpts
            and _CLAIM_MANDATORY.search(claim_for_obligation)
            and any(_PERMISSIVE.search(excerpt) for excerpt in text_excerpts)
            and not any(_SOURCE_MANDATORY.search(excerpt) for excerpt in text_excerpts)
        ):
            code = "obligation_reversal"
            if code not in seen_codes:
                seen_codes.add(code)
                warnings.append("部分条文原文为授权性表述（如“可以”），答复中存在强制性措辞，建议对照原文核验")

    return warnings


def _rejection_reason(block: CandidateBlock, evidence: TurnEvidence) -> str | None:
    """保留用于兼容辅助函数测试；deliver() 线上交付已切换为软告警模式，不再静默删除正常正文段落。"""
    if block.is_ui_widget:
        return _ui_widget_rejection_reason(block, evidence)
    warnings = _soft_audit_warnings(block, evidence)
    return warnings[0] if warnings else None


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
    soft_warnings: list[str] = []
    for block in blocks:
        if not block.evidence_ids:
            if block.is_ui_widget:
                widget_reason = _ui_widget_rejection_reason(block, evidence)
                if widget_reason == "widget_evidence_matrix_supported_without_evidence":
                    missing = True
                    _pop_dangling_lead_in(paragraphs)
                    continue
            paragraphs.append(ChatParagraph(text=block.markdown, citations=[]))
            continue
        block_warnings = _soft_audit_warnings(block, evidence)
        for w in block_warnings:
            if w not in soft_warnings:
                soft_warnings.append(w)
                logger.info("chat_delivery_soft_warning warning=%s", w)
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
    def _parse_widget_json(text: str, kind: str) -> dict | None:
        tag = f"```{kind}"
        if tag not in text:
            return None
        lines = text.strip().splitlines()
        if len(lines) < 3 or not lines[0].strip().lower().startswith(tag):
            return None
        try:
            parsed = json.loads("\n".join(lines[1:-1]).strip())
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) and parsed else None

    def _widget_identity(kind: str, payload: dict) -> tuple:
        if kind == "ui:version-diff":
            return (
                kind,
                str(payload.get("document_title") or ""),
                str(payload.get("base_label") or ""),
                str(payload.get("target_label") or ""),
            )
        if kind == "ui:deadline":
            return (
                kind,
                str(payload.get("mode") or ""),
                str(payload.get("title") or ""),
                str(payload.get("start_date") or ""),
                str(payload.get("end_date") or ""),
            )
        if kind == "ui:calculator":
            return (
                kind,
                str(payload.get("mode") or ""),
                str(payload.get("title") or ""),
            )
        return (kind, json.dumps(payload, sort_keys=True, ensure_ascii=False))

    paragraphs = _strip_orphan_headings(paragraphs)
    for widget_kind, widget_payload in context.auto_widgets:
        fence_tag = f"```{widget_kind}"
        target_identity = _widget_identity(widget_kind, widget_payload)
        widget_md = (
            f"```{widget_kind}\n"
            f"{json.dumps(widget_payload, ensure_ascii=False)}\n"
            "```"
        )
        replaced = False
        has_matching = False
        new_paragraphs: list[ChatParagraph] = []
        for p in paragraphs:
            if fence_tag in p.text:
                parsed = _parse_widget_json(p.text, widget_kind)
                if parsed is not None:
                    if _widget_identity(widget_kind, parsed) == target_identity:
                        has_matching = True
                    new_paragraphs.append(p)
                elif not replaced:
                    # 模型输出了空壳或非法 JSON 占位块时，原地替换为服务端确定性 widget
                    new_paragraphs.append(ChatParagraph(text=widget_md, citations=p.citations))
                    replaced = True
                else:
                    new_paragraphs.append(p)
            else:
                new_paragraphs.append(p)
        paragraphs = new_paragraphs
        if not has_matching and not replaced:
            paragraphs.append(ChatParagraph(text=widget_md, citations=[]))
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
            status,
            paragraphs,
            delivered_citations,
            question=request.question,
            as_of=context.as_of,
            warnings=soft_warnings,
        ),
    )
