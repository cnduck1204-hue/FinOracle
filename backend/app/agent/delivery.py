import json
import logging
import math
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import partial
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.answer_guards import (
    filter_tool_objects,
    named_ratios,
    ratio_results,
    source_ratios,
)
from app.agent.articles import article_label
from app.agent.calculation_facts import (
    CalculationFact,
    calculation_facts,
    deadline_warnings,
    fraction_warnings,
    gap_warnings,
    matches_calculation,
)
from app.agent.citation_markers import (
    OPEN_MARKUP,
    hide_aliases,
    literal_numbers,
    normalize_aliases,
)
from app.agent.citations import (
    CitationBuilder,
    EvidenceId,
    insufficient,
    review_evidence,
)
from app.agent.claim_review import (
    Review,
    conflicting_boundary,
    contradictions,
    mentions_outcome,
    named_floor_conflict,
    review_question,
    strict_boundary,
    version_review,
)
from app.agent.context import ChatContext
from app.agent.explicit_conflicts import (
    card_floor_conflict,
    coverage_gap,
    explicit_conflict,
)
from app.agent.report_calendar import calendar_review
from app.rag.parsing.text_utils import compact
from app.schemas.chat import (
    AnswerCheck,
    ChatParagraph,
    ChatRequest,
    ChatResponse,
    ChatVersionReference,
)

logger = logging.getLogger(__name__)

_MARKER = re.compile(r"\[\[([a-zA-Z][a-zA-Z0-9_-]{0,79})\]\]")
_CODE_WRAPPED_MARKER = re.compile(r"\x60\s*(\[\[e[0-9a-f]{16}\]\])\s*\x60")
_HTML_SPAN_TAG = re.compile(
    r"</?(?:span|ref|cite|sup)(?:\s+[^>\n]{0,120})?>", re.IGNORECASE
)
_TOOL_TAG = re.compile(r"</?[|｜]{1,2}DSML")
_CONTROL_CHAR = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)")
_STATUS_ASSERTION = re.compile(
    r"现行有效|仍然有效|继续有效|"
    r"\b(?:in force|currently effective)\b",
    re.IGNORECASE,
)
_EFFECTIVE_DATE_CLAIM = re.compile(
    r"(?:自|于)[^。\n]{0,8}?(\d{4})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})\s*日?[^。\n]{0,6}?(?:生效|起执行|施行|开始适用)|"
    r"(?:\beffective\s+(?:from|on|as of)\s+|(?:生效|施行)日(?:期)?\s*[为:：]?\s*)(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})(?:日|\b)",
    re.IGNORECASE,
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


_CARD_OPEN = re.compile(r"```ui:(?:calculator|deadline)(?=\n)")
_OPEN_UI_FENCE = re.compile(
    r"(?:^|\n) {0,3}(?:`{3,}|~{3,})[ \t]*(?:\r?\n)?ui:[\s\S]*\Z", re.I
)
# A frame can end halfway through the opening fence, whitespace or the ui: prefix.
_UI_PREFIX = re.compile(
    r"(?:^|\n) {0,3}(?:`{1,2}|~{1,2}|(?:`{3,}|~{3,})[ \t]*\r?\n?(?:u|ui)?)\Z",
    re.I,
)
_BROKEN_UI_FENCE = re.compile(
    r"(^|\n)( {0,3}(?:`{3,}|~{3,}))[ \t]*\r?\n(ui:[a-z0-9_-]+)[ \t]*\r?\n", re.I
)
_COMPLETE_UI_FENCE = re.compile(
    r"(?:^|\n) {0,3}(?P<fence>(?P<mark>[`~])(?P=mark){2,})[ \t]*"
    r"(?P<kind>ui:[a-z0-9_-]+)[ \t]*\r?\n[\s\S]*?\n"
    r" {0,3}(?P=fence)(?P=mark)*[ \t]*\r?(?=\n|\Z)",
    re.I,
)


_UI_FENCE_KIND_RE = re.compile(
    r"^\s*(?:`{3,}|~{3,})[ \t]*(ui:[a-z0-9_-]{1,32})(?=[ \t\r\n]|\Z)", re.I
)
_PENDING_UI_KIND_RE = re.compile(
    r"(?:^|\n) {0,3}(?P<fence>(?P<mark>[`~])(?P=mark){2,})[ \t]*(?P<kind>ui:[a-z0-9_-]{1,32})[ \t]*\r?\n",
    re.I,
)
# Tier 2 structural cards stream partial JSON in draft mode with a clear
# unverified-draft badge; Tier 1 (tool-backed) and Tier 3 (numeric/chart/matrix)
# stay withheld behind a skeleton placeholder until delivery verification.
STREAMABLE_UI_KINDS = frozenset(
    {
        "ui:checklist",
        "ui:timeline",
        "ui:comparison",
        "ui:tier-list",
        "ui:layers",
        "ui:doc-card",
        "ui:relation-cards",
        "ui:quiz",
    }
)
# Keep compliance-sensitive blocks and everything after them withheld until
# final delivery so trailing prose never streams past a pending skeleton.
HELD_DRAFT_UI_KINDS = frozenset({"ui:metric-cards", "ui:evidence-matrix"})
# Unlike OPEN_MARKUP, do not hold ordinary JSON '[' array brackets; hold only
# potential internal alias markers, tool tags, or trailing fence characters.
_UI_STREAM_TAIL = re.compile(
    r"(?:[\[［]{2}[^\[\]［］\n]{0,80}"
    r"|[\[［](?:e[0-9a-z_]{0,80}|[^\[\]［］\n]{1,40}[，,、 \t:：]{1,12}e[0-9a-z_]{0,80})[\]］]?"
    r"|(?<![0-9a-z_])e[0-9a-f]{0,16}[\]］]?"
    r"|</?(?:[|｜]{1,2}(?:D(?:S(?:M)?)?)?)?"
    r"|(?:^|\n) {0,3}(?:`{1,}|~{1,})[ \t]*\r?)\Z",
    re.I,
)


def _ui_fence_kind(text: str) -> str:
    match = _UI_FENCE_KIND_RE.match(text)
    return match[1].lower() if match else "ui:unknown"


def pending_ui_card_kind(pending: str) -> str | None:
    """Return the normalized ui:* kind when an open fence header is complete."""
    if not pending:
        return None
    match = _PENDING_UI_KIND_RE.search(pending)
    return match["kind"].lower() if match else None


def sanitize_deadline_span(card: dict) -> dict:
    """Return the canonical sanitized span deadline payload."""
    return {
        "mode": "span",
        "title": "日期测算",
        "start_date": card["start_date"],
        "end_date": card["end_date"],
        "note": "仅展示测算日期，请另行核实起算依据及适用条件。",
    }


def tool_preview_payload(name: str, result: dict) -> tuple[str, dict] | None:
    """Extract an ephemeral preview card directly from a successful tool result."""
    if result.get("error") or result.get("missing_basis"):
        return None
    widget = result.get("widget")
    if not isinstance(widget, dict) or not widget:
        return None
    if name == "compare_document_versions":
        return "ui:version-diff", widget
    if name == "calculate_regulatory_ratio":
        widget_type = result.get("widget_type")
        if widget_type == "ui:calculator":
            return "ui:calculator", widget
        if widget_type == "ui:deadline" and widget.get("mode") == "span":
            return "ui:deadline", sanitize_deadline_span(widget)
    return None


def split_draft_stream(
    text: str, active_ui_fence: tuple[str, str] | None = None
) -> tuple[str, str, tuple[str, str] | None]:
    """Stream prose and Tier 2 structural ui:* JSON incrementally while hiding internal aliases."""
    _reject_tool_protocol(text)
    chunks: list[str] = []
    remaining = text
    while remaining:
        if active_ui_fence is not None:
            _kind, fence = active_ui_fence
            mark = fence[0]
            close_re = re.compile(
                rf"(?:^|\n) {{0,3}}{re.escape(mark)}{{{len(fence)},}}[ \t]*\r?\n"
            )
            if close_match := close_re.search(remaining):
                part = remaining[: close_match.end()]
                chunks.append(hide_aliases(_HTML_SPAN_TAG.sub("", part)))
                remaining = remaining[close_match.end() :]
                active_ui_fence = None
                continue
            tail = _UI_STREAM_TAIL.search(remaining)
            safe = remaining[: tail.start()] if tail else remaining
            chunks.append(hide_aliases(_HTML_SPAN_TAG.sub("", safe)))
            return "".join(chunks), tail[0] if tail else "", active_ui_fence

        first_header = _PENDING_UI_KIND_RE.search(remaining)
        if first_header:
            first_kind = first_header["kind"].lower()
            if first_kind in HELD_DRAFT_UI_KINDS:
                prefix_visible, prefix_pending = split_stream_text(
                    remaining[: first_header.start()]
                )
                chunks.append(prefix_visible)
                return (
                    "".join(chunks),
                    prefix_pending + remaining[first_header.start() :],
                    None,
                )
            if first_kind in STREAMABLE_UI_KINDS:
                prefix_visible, prefix_pending = split_stream_text(
                    remaining[: first_header.start()]
                )
                chunks.append(prefix_visible)
                chunks.append(
                    hide_aliases(
                        _HTML_SPAN_TAG.sub(
                            "",
                            prefix_pending
                            + remaining[first_header.start() : first_header.end()],
                        )
                    )
                )
                active_ui_fence = (first_kind, first_header["fence"])
                remaining = remaining[first_header.end() :]
                continue

        visible, pending = split_stream_text(remaining)
        chunks.append(visible)
        return "".join(chunks), pending, None
    return "".join(chunks), "", active_ui_fence


def _reject_tool_protocol(text: str) -> None:
    if _TOOL_TAG.search(text):
        raise ValueError("Tool protocol in assistant text")


def split_stream_text(text: str) -> tuple[str, str]:
    """Hide internal markers and retain any unfinished marker, UI widget fence, or tool tag."""
    _reject_tool_protocol(text)
    if "`" in text or "~" in text:
        text = _BROKEN_UI_FENCE.sub(r"\1\2\3\n", text)
        text = _CODE_WRAPPED_MARKER.sub(r"\1", text)
        # Calculator/deadline cards are rendered only after turn-local verification.
        # Other complete widgets can still enter the preview immediately.
        if "```" in text or "~~~" in text:
            text = _COMPLETE_UI_FENCE.sub(
                lambda m: (
                    "\n"
                    if m["kind"].lower() in ("ui:calculator", "ui:deadline")
                    else m[0]
                ),
                text,
            )
        last_complete_end = 0
        for match in _COMPLETE_UI_FENCE.finditer(text):
            last_complete_end = match.end()
        open_ui = _OPEN_UI_FENCE.search(text, pos=last_complete_end)
        tail = (
            open_ui
            or _UI_PREFIX.search(text, pos=last_complete_end)
            or OPEN_MARKUP.search(text)
        )
    else:
        tail = OPEN_MARKUP.search(text)
    visible = text[: tail.start()] if tail else text
    visible, pending = filter_tool_objects(visible, streaming=True)
    return hide_aliases(_HTML_SPAN_TAG.sub("", visible)), pending + (
        tail[0] if tail else ""
    )


@dataclass
class TurnEvidence:
    by_original: dict[EvidenceId, str] = field(default_factory=dict)
    by_alias: dict[str, EvidenceId] = field(default_factory=dict)
    sources: dict[str, dict] = field(default_factory=dict)
    calculations: list[CalculationFact] = field(default_factory=list)
    calculation_cards: list[tuple[str, dict]] = field(default_factory=list)
    blocked_calculation_card_keys: set[tuple[str, str]] = field(default_factory=set)
    question_values: set[tuple[Decimal, str]] = field(default_factory=set)
    derived_rates: set[tuple[str, Decimal]] = field(default_factory=set)
    has_diff: bool = False
    queried: bool = False
    tool_notes: list[str] = field(default_factory=list)

    def _alias(self, original: EvidenceId) -> str:
        if original not in self.by_original:
            alias = f"e{uuid4().hex[:16]}"
            self.by_original[original] = alias
            self.by_alias[alias] = original
        return self.by_original[original]

    def record(self, result: dict) -> dict:
        self.queried = True
        self.has_diff |= {"changes", "base_version", "target_version"} <= result.keys()
        if missing := result.get("missing_basis"):
            self.tool_notes.append("测算时未取得" + "、".join(missing) + "的原文。")
        if unavailable := result.get("unavailable"):
            self.tool_notes.append(f"原答复中有 {unavailable} 条引用无法复核。")
        result = result.copy()
        if "evidence" in result:
            evidence = [
                {**source, "id": self._alias(source["id"])}
                for source in result["evidence"]
            ]
            self.sources.update({source["id"]: source for source in evidence})
            result["evidence"] = evidence
        if "evidence_ids" in result:
            result["evidence_ids"] = [
                self._alias(ref) for ref in result["evidence_ids"]
            ]
        if not result.get("error"):
            self.calculations.extend(calculation_facts(result, self.sources))
            if result.get("widget_type") in (
                "ui:calculator",
                "ui:deadline",
            ) and result.get("widget"):
                card_kind = result["widget_type"]
                card = result["widget"]
                self.calculation_cards.append((card_kind, card))
                if missing:
                    card_key = (
                        card_kind,
                        json.dumps(card, sort_keys=True, ensure_ascii=False),
                    )
                    self.blocked_calculation_card_keys.add(card_key)
        for key in ("relations", "related_articles", "repealed_documents", "changes"):
            if key in result:
                result[key] = [
                    {**item, "evidence_id": self._alias(item["evidence_id"])}
                    if item.get("evidence_id") is not None
                    else item
                    for item in result[key]
                ]
        if "changes" in result and "version_evidence_id" in result:
            # 对比卡由交付端追加，模型已有逐条 changes，无需重复传输原文。
            result.pop("widget", None)
        if result.get("version_evidence") is not None:
            ve = result["version_evidence"]
            aliased = {**ve, "id": self._alias(ve["id"])}
            self.sources[aliased["id"]] = aliased
            result["version_evidence"] = aliased
        if result.get("version_evidence_id") is not None:
            result["version_evidence_id"] = self._alias(result["version_evidence_id"])
            alias = result["version_evidence_id"]
            if (
                "changes" in result
                and alias in self.sources
                and not result.get("error")
            ):
                # Keep the server receipt separate from the model-visible dict.
                self.sources[alias] = {
                    **self.sources[alias],
                    "diff_record": {
                        key: result[key]
                        for key in (
                            "changes",
                            "summary",
                            "base_version",
                            "target_version",
                            "base_document",
                            "document_id",
                        )
                        if key in result
                    },
                }
        return result


@dataclass(frozen=True)
class CandidateBlock:
    markdown: str
    evidence_ids: tuple[str, ...]
    cleaned_markers: bool = False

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

    def render(
        self,
        numbers: dict[str, int],
        versions: dict[str, str],
        *,
        sources: dict[str, dict] | None = None,
    ) -> str:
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

        def structured_text(cell: str) -> str:
            # Only a bare placeholder requests the registry text. Never overwrite a
            # substantive comparison, even if a version is cited for the first time.
            if _MARKER_GROUP.fullmatch(cell.strip()) and all(
                m in versions for m in _MARKER.findall(cell)
            ):
                if statement := version_text(cell):
                    return " " + statement.replace("|", r"\|") + " "
            rendered = _prose(cell, number)
            if sources:
                for claim, markers in _marked_claims(
                    _prose(cell, lambda x: x, keep_code=False)
                ):
                    for marker in dict.fromkeys(markers):
                        if marker in versions and _version_conflict(
                            claim, sources[marker]
                        ):
                            detail = (
                                versions[marker].replace("|", r"\|").replace("\n", " ")
                            )
                            rendered += (
                                f"（版本冲突，请核对：{detail}[{numbers[marker]}]）"
                            )
            return rendered

        if not versions:
            return _prose(self.markdown, number)
        table = self.is_table
        lines = []
        for line in self.markdown.splitlines():
            if table:
                lines.append(
                    "|".join(
                        structured_text(cell) for cell in _CELL_SEPARATOR.split(line)
                    )
                )
            elif item := _LIST_ITEM.match(line):
                lines.append(item[1] + structured_text(line[item.end() :]).strip())
            else:
                lines.append(_prose(line, number))
        return "\n".join(lines)


def _markdown_blocks(text: str, *, dropped_ui: list[str] | None = None) -> list[str]:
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
        if re.match(r"^(?:`{3,}|~{3,})[ \t]*ui:", first_line, re.IGNORECASE):
            kind = _ui_fence_kind(first_line)
            if dropped_ui is not None:
                dropped_ui.append(kind)
            logger.info("chat_delivery_unclosed_ui_fence_dropped kind=%s", kind)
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
    return normalize_aliases(literal_numbers(_HTML_SPAN_TAG.sub("", prose)))


def _is_negated_article_mention(claim: str, match: re.Match[str]) -> bool:
    """只在误引提示中排除辟谣时复述的条号。"""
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


def _contains_boolean(value: object) -> bool:
    if isinstance(value, dict):
        return any(_contains_boolean(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_boolean(v) for v in value)
    return isinstance(value, bool)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Ambiguous card field")
    return obj


def _exact_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or Decimal(str(value)) != Decimal(raw):
        raise ValueError("Lossy card value")
    return value


def _widget_payload(markdown: str, *, strict: bool = False) -> dict:
    try:
        raw = "\n".join(markdown.splitlines()[1:-1])
        payload = (
            json.loads(
                raw,
                object_pairs_hook=_unique_fields,
                parse_float=_exact_float,
                parse_constant=_exact_float,
            )
            if strict
            else json.loads(raw)
        )
    except (ValueError, InvalidOperation, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _same_amounts(payload: dict, card: dict) -> bool:
    # Only these two input sets consist entirely of monetary values. A matching
    # ratio alone does not imply matching inputs. Never scale ratings or buffers.
    fields = {
        "capital_adequacy": {"cet1", "tier1", "total", "rwa"},
        "solvency": {"core", "actual", "minimum"},
    }.get(card.get("kind"))
    inputs = payload.get("inputs")
    scales = {"元": 1, "万元": 10_000, "亿元": 100_000_000}
    unit = payload.get("unit")
    if (
        not fields
        or not isinstance(inputs, dict)
        or inputs.keys() != fields
        or card["inputs"].keys() != fields
        or not isinstance(unit, str)
        or unit not in scales
        or card["unit"] not in scales
        or unit == card["unit"]
        or payload | {"unit": card["unit"], "inputs": card["inputs"]} != card
    ):
        return False
    return all(
        isinstance(x, (int, float))
        and Fraction(str(x)) * scales[unit]
        == Fraction(str(card["inputs"][key])) * scales[card["unit"]]
        for key, x in inputs.items()
    )


def _calculation_card(kind: str, payload: dict, evidence: TurnEvidence) -> dict | None:
    # JSON booleans compare equal to Python 1/0. Never coerce a model field.
    if _contains_boolean(payload):
        return None
    span = kind == "ui:deadline" and payload.get("mode") == "span"
    labels = {"title", "start_label", "end_label", "note"} if span else {"title"}
    if any(not isinstance(payload.get(key, ""), str) for key in labels):
        return None
    equivalents = []
    for card_kind, card in evidence.calculation_cards:
        if card_kind != kind:
            continue
        # Prefer a literal match, otherwise require a unique equivalent call.
        candidate = payload | {k: card[k] for k in labels if k in card}
        if candidate != card:
            if kind == "ui:calculator" and _same_amounts(candidate, card):
                equivalents.append(card)
            continue
        if span:
            # Neither the tool's generic note nor a rewritten caption proves
            # the legal trigger or exceptions for this particular scenario.
            return sanitize_deadline_span(card)
        return card
    return equivalents[0] if len(equivalents) == 1 else None


def _widget_ids(markdown: str, evidence: TurnEvidence) -> tuple[str, ...]:
    explicit = tuple(dict.fromkeys(_MARKER.findall(markdown)))
    if explicit:
        return explicit
    payload = _widget_payload(markdown)
    by_article: dict[str, list[str]] = {}
    for alias, source in evidence.sources.items():
        if label := article_label(source.get("article") or ""):
            by_article.setdefault(label, []).append(alias)
    aliases = []
    is_card = markdown.lstrip(" `").startswith("ui:doc-card")
    items = payload.get("items") if is_card else None
    for item in items if isinstance(items, list) else [payload]:
        title = item.get("title") if is_card and isinstance(item, dict) else None
        joined = "\n".join(_iter_json_strings(item))
        for match in _ARTICLE.finditer(joined):
            matches = by_article.get(article_label(match[0]), [])
            if title:
                matches = [
                    alias
                    for alias in matches
                    if isinstance(title, str)
                    and _title_key(evidence.sources[alias].get("document", title) or "")
                    == _title_key(title)
                ]
            elif len(matches) > 1:
                prefix = joined[max(0, match.start() - 24) : match.start()].rstrip(
                    " \t》」』\"'）)"
                )
                hint = re.search(r"([\u4e00-\u9fff]{2,20})$", prefix)
                if hint:
                    hint_key = _title_key(hint[1])
                    narrowed = [
                        alias
                        for alias in matches
                        if hint_key
                        in _title_key(evidence.sources[alias].get("document") or "")
                    ]
                    if len(narrowed) == 1:
                        matches = narrowed
            if len(matches) == 1 and matches[0] not in aliases:
                aliases.append(matches[0])
    return tuple(aliases)


def _auto_calculation_card(
    evidence: TurnEvidence,
) -> tuple[str, dict, str | None] | None:
    """Select a unique, basis-complete tool card safe for automatic append."""
    if not evidence.calculation_cards:
        return None
    unique: dict[tuple[str, str], tuple[str, dict]] = {}
    for kind, card in evidence.calculation_cards:
        key = (kind, json.dumps(card, sort_keys=True, ensure_ascii=False))
        unique.setdefault(key, (kind, card))
    if len(unique) != 1:
        logger.info(
            "chat_delivery_calc_card_skipped reason=multiple_cards count=%d",
            len(unique),
        )
        return None
    card_key, (kind, card) = next(iter(unique.items()))
    if card_key in evidence.blocked_calculation_card_keys:
        logger.info(
            "chat_delivery_calc_card_skipped kind=%s reason=missing_basis", kind
        )
        return None
    if kind == "ui:calculator":
        calc_kind = card.get("kind") if isinstance(card.get("kind"), str) else None
        return kind, card, calc_kind
    if kind == "ui:deadline" and card.get("mode") == "span":
        # Keep the same sanitized wording as _calculation_card() so unverified
        # labels or notes never leak onto the auto-appended span card.
        return kind, sanitize_deadline_span(card), "span"
    logger.info("chat_delivery_calc_card_skipped kind=%s reason=requires_review", kind)
    return None


def _repair_quote_marker(text: str, evidence: TurnEvidence) -> str:
    # Never infer a citation from a number or from a similar-looking title.
    markers = list(_MARKER.finditer(text))
    if len(markers) != 1:
        return text
    marker = markers[0]
    src = evidence.sources.get(marker[1], {})
    if not src.get("version_id") or not src.get("content"):
        return text
    claim = text[: marker.start()].strip()
    labels = {article_label(a) for a in _ARTICLE.findall(claim)}
    if len(labels) > 1:
        return text

    def normalize(t: str) -> str:
        return re.sub(r"[\s*，,。；;、：:]", "", t)

    titles = _DOCUMENT_TITLE.findall(claim)
    if titles and any(t != src.get("document") for t in titles):
        return text
    body = _DOCUMENT_TITLE.sub("", _ARTICLE.sub("", claim)).removeprefix("规定")
    quote = normalize(body)
    if len(quote) < 16:
        return text
    # A paraphrase between two independently quoted clauses must not erase
    # their shared attribution. Require both anchors in the same order.
    clauses = [normalize(c) for c in re.split(r"[。；]", body) if normalize(c)]

    def supports(other: dict) -> bool:
        content = normalize(other.get("content") or "")
        if quote in content:
            return True
        if len(clauses) != 2 or min(map(len, clauses)) < 20:
            return False
        # Only allow omissions between verbatim clauses, never substitutions.
        # Every remaining phrase must occur, in order, in the source.
        first = clauses[0]
        if first not in content:
            return False
        tail = content.partition(first)[2]
        pieces = re.split(r"[，,。；;]", re.split(r"[。；]", body)[1])
        for phrase in pieces:
            fragment = normalize(phrase)
            if not fragment:
                continue
            for part in re.split(r"(?<=应)(?=.{5,})", fragment):
                if len(part) < 4 or part not in tail:
                    return False
                tail = tail.partition(part)[2]
        return True

    if supports(src):
        return text
    matches = [
        alias
        for alias, other in evidence.sources.items()
        if other.get("version_id") == src["version_id"]
        and other.get("document_id") == src.get("document_id")
        and (not labels or article_label(other.get("article") or "") in labels)
        and supports(other)
    ]
    if len(matches) == 1:
        return text[: marker.start(1)] + matches[0] + text[marker.end(1) :]
    return text


def _candidate_blocks(
    text: str, evidence: TurnEvidence, *, dropped_ui: list[str] | None = None
) -> tuple[list[CandidateBlock], bool]:
    if not isinstance(text, str) or not text.strip() or len(text) > 16_000:
        raise ValueError("Invalid assistant message")
    if _CONTROL_CHAR.search(text):
        raise ValueError("Unexpected control character in assistant message")
    _reject_tool_protocol(text)
    text = _BROKEN_UI_FENCE.sub(r"\1\2\3\n", text)
    blocks = []
    rejected = False
    table_index = None
    for index, markdown in enumerate(_markdown_blocks(text, dropped_ui=dropped_ui)):
        if match := _COMPLETE_UI_FENCE.fullmatch(markdown):
            # React Markdown accepts case, spaces and tilde variants. Canonicalize
            # only the envelope; never parse/re-encode unverified JSON here.
            kind = match["kind"].lower()
            if kind in ("ui:calculator", "ui:deadline", "ui:version-diff"):
                body = "\n".join(markdown.splitlines()[1:-1])
                markdown = f"```{kind}\n{body}\n```"
            markdown = normalize_aliases(markdown)
            widget_ids = _widget_ids(markdown, evidence)
            reason = (
                "too_many_markers"
                if len(widget_ids) > 20
                else "unknown_marker"
                if any(marker not in evidence.sources for marker in widget_ids)
                else "malformed_marker"
                if "[[e" in _MARKER.sub("", markdown)
                else None
            )
            if reason is not None:
                logger.info(
                    "chat_delivery_ui_fence_rejected kind=%s reason=%s", kind, reason
                )
                rejected = True
                continue
            blocks.append(CandidateBlock(markdown, widget_ids))
            continue
        markers = []

        if "{" in markdown:
            markdown, _ = filter_tool_objects(markdown, streaming=False)
            if not markdown.strip() or re.fullmatch(
                r"(?is)\s*(?:`{3,}|~{3,})(?:json)?\s*(?:`{3,}|~{3,})?\s*", markdown
            ):
                continue

        def remove_markers(prose: str) -> str:
            markers.extend(_MARKER.findall(prose))
            return _MARKER.sub("", prose)

        markdown = _CODE_WRAPPED_MARKER.sub(r"\1", markdown)
        # Code examples cannot bind sources, nor bypass the public output filter.
        if _FENCE.match(markdown):
            markdown = hide_aliases(markdown)
        elif "`" in markdown:
            markdown = _INLINE_CODE.sub(lambda m: hide_aliases(m[0]), markdown)
        markdown = _prose(markdown, _normalize_markers)
        markdown = _prose(markdown, lambda t: _repair_quote_marker(t, evidence))
        has_body = bool(_prose(markdown, remove_markers).strip())
        raw_ids = tuple(dict.fromkeys(markers))
        valid_ids = tuple(m for m in raw_ids if m in evidence.sources)
        invalid_ids = tuple(m for m in raw_ids if m not in evidence.sources)

        malformed = "e-invalid" in invalid_ids

        # 纯伪造引用（整段仅含库内不存在的标记，无任何真实依据）仍严格拒绝；
        # 若段落已有真实依据、仅混入拼写瑕疵/未闭合残片或超出 20 条上限，仅剥离无效标记并保留连贯正文。
        if invalid_ids and not valid_ids:
            if not has_body and table_index == index - 1 and blocks:
                blocks.pop()
            rejected = True
            continue

        kept_ids = valid_ids[:20]
        cleaned = bool(invalid_ids or len(valid_ids) > 20)
        if cleaned:
            kept_set = set(kept_ids)

            def strip_unkept(prose: str) -> str:
                return _MARKER.sub(
                    lambda match: match[0] if match[1] in kept_set else "",
                    prose,
                )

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
                ids = tuple(dict.fromkeys((*table.evidence_ids, *ids)))
                cleaned |= table.cleaned_markers or len(ids) > 20
                if len(ids) > 20:
                    ids = ids[:20]
                    markdown = _prose(
                        markdown,
                        lambda text: _MARKER.sub(
                            lambda match: match[0] if match[1] in ids else "", text
                        ),
                    )
                has_body = True
        if not has_body and not version_placeholder:
            if raw_ids or malformed:
                rejected = True
            continue
        block = CandidateBlock(markdown, ids, cleaned)
        blocks.append(block)
        if block.is_table:
            table_index = index
    return blocks, rejected


_REPEALED_CLAIM = re.compile(
    r"已(?:经)?(?:废止|失效)|已被废止|\bhas been repealed\b", re.IGNORECASE
)
_HEADING_LINE = re.compile(r"^\s*(#{1,6})\s+\S[^\n]*\Z")
_DANGLING_LEAD_IN = re.compile(r"^[^\n]{1,45}[：:]\s*\Z")
_DEDUCTIVE_TAIL = re.compile(
    r"^(?:因此|所以|也就是说|换言之|换句话说|据此|由此可见|由此|故而|简言之|综上)[，,]"
)
_NEW_RULE_CLAIM = re.compile(
    r"豁免|例外|除外|但书|另有|另行|另需|补充规定|特别规定|处罚|罚款|罚金|另须|必须|应当|义务"
    r"|\d+(?:\.\d+)?\s*％"
)


_MARKER_GROUP = re.compile(rf"(?:{_MARKER.pattern}[ \t]*)+")
_DOCUMENT_TITLE = re.compile(r"《([^《》\n]+)》")
_NEGATED_REPEALED_CLAIM = re.compile(
    r"(?:未(?:标注|标明|登记|写明|认定|确认)(?:该制度|其|为)?|并非|不是|非|尚未)"
    r"[^。；，,\n]{0,10}(?:已(?:经)?(?:废止|失效)|已被废止)"
)
_NEGATED_STATUS_ASSERTION = re.compile(
    r"(?:未(?:标注|标明|登记|写明|认定|确认)(?:该制度|其|为)?|并非|不是|非|不可作为|不能作为|不代表|不算|不再)"
    r"[^。；，,\n]{0,10}(?:现行有效|仍然有效|继续有效)"
)
_CASE_RESTATE_PREFIX = re.compile(
    r"(?:仅|已|达|共|约|逾期|拖欠|本行|该行|该公司|本公司|该笔|本笔|本次)(?:为|是|:|：)?\s*$"
)
_QUANTITY = re.compile(
    r"(?<![\d.])(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*(%|个百分点|亿元|万元|元|天|工作日|日内|个月)"
)


def _claims(block: CandidateBlock) -> Iterator[tuple[str, tuple[str, ...]]]:
    """连续标记共同引用前面的文字，不能借用其他结论或整轮的来源。"""
    prose = _prose(block.markdown, lambda value: value, keep_code=False)
    if block.is_table and not re.search(r"\n\n\s*\[\[", prose):
        for row in prose.splitlines()[2:]:
            for cell in _CELL_SEPARATOR.split(row):
                if _MARKER.search(cell):
                    yield from _marked_claims(cell)
        return
    yield from _marked_claims(prose)


def _marked_claims(prose: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    start = 0
    for match in _MARKER_GROUP.finditer(prose):
        yield prose[start : match.start()], tuple(_MARKER.findall(match[0]))
        start = match.end()
    if tail := prose[start:].strip(" \t\r\n。；，、！？.!?|*"):
        yield tail, ()


def _title_key(title: str) -> str:
    return compact(unicodedata.normalize("NFKC", title))


def _has_affirmative_status_assertion(
    claim: str, *, include_still_valid: bool = True
) -> bool:
    scrubbed = _NEGATED_STATUS_ASSERTION.sub("", claim.replace("尚未生效", ""))
    return bool(
        _STATUS_ASSERTION.search(scrubbed)
        or (include_still_valid and "仍有效" in scrubbed)
    )


def _has_affirmative_repealed_claim(claim: str) -> bool:
    return bool(_REPEALED_CLAIM.search(_NEGATED_REPEALED_CLAIM.sub("", claim)))


def _version_conflict(claim: str, source: dict) -> bool:
    claim = unicodedata.normalize("NFKC", claim).replace("**", "")
    status = source.get("validity_status")
    return bool(
        not source.get("requested_version_found")
        or source.get("date_status_conflict")
        or (_has_affirmative_repealed_claim(claim) and status != "repealed")
        or ("尚未生效" in claim and status != "not_yet_effective")
        or (_has_affirmative_status_assertion(claim) and status != "effective")
        or (
            _EFFECTIVE_DATE_CLAIM.search(claim)
            and not _matches_effective_date_metadata(claim, [source])
        )
        or (
            source.get("document")
            and any(
                _title_key(t) != _title_key(source["document"])
                for t in _DOCUMENT_TITLE.findall(claim)
            )
        )
    )


def _version_prose_consistent(block: CandidateBlock, evidence: TurnEvidence) -> bool:
    if block.preserves_structure:
        return False
    found = False
    for claim, markers in _claims(block):
        versions = [
            evidence.sources[m]
            for m in markers
            if "requested_version_found" in evidence.sources[m]
        ]
        if not versions:
            continue
        found = True
        if not claim.strip() or any(
            not source["requested_version_found"]
            or source.get("date_status_conflict")
            or (
                source.get("document")
                and _title_key(source["document"]) not in _title_key(claim)
            )
            for source in versions
        ):
            return False
        statuses = {source.get("validity_status") for source in versions}
        if _has_affirmative_repealed_claim(claim) and statuses != {"repealed"}:
            return False
        if "尚未生效" in claim and statuses != {"not_yet_effective"}:
            return False
        if _has_affirmative_status_assertion(claim) and statuses != {"effective"}:
            return False
        if _EFFECTIVE_DATE_CLAIM.search(claim) and not _matches_effective_date_metadata(
            claim, versions
        ):
            return False
    return found


def _strip_orphan_headings(paragraphs: list[ChatParagraph]) -> list[ChatParagraph]:
    """移除因段落过滤而悬空的纯 Markdown 标题，避免交付残缺空小节。"""
    cleaned: list[ChatParagraph] = []
    for paragraph in paragraphs:
        current = _HEADING_LINE.match(paragraph.text.strip())
        if current:
            level = len(current.group(1))
            while cleaned:
                prev = _HEADING_LINE.match(cleaned[-1].text.strip())
                if prev and not cleaned[-1].citations and len(prev.group(1)) >= level:
                    cleaned.pop()
                else:
                    break
        cleaned.append(paragraph)
    while (
        cleaned
        and not cleaned[-1].citations
        and _HEADING_LINE.match(cleaned[-1].text.strip())
    ):
        cleaned.pop()
    return cleaned


def _matches_effective_date_metadata(claim: str, sources: list[dict]) -> bool:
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
    """时效词仅作提醒。时效登记与原文引用分开核对。"""
    content = "\n".join(s.get("content", "") for s in sources)
    if "继续有效" in content:
        claim = claim.replace("继续有效", "")
    statuses = {s.get("validity_status") for s in sources}
    if "尚未生效" in claim and "not_yet_effective" not in statuses:
        return False
    if _has_affirmative_status_assertion(claim, include_still_valid=False):
        return False
    if _has_affirmative_repealed_claim(claim) and "repealed" not in statuses:
        return False
    if _EFFECTIVE_DATE_CLAIM.search(claim):
        return _matches_effective_date_metadata(claim, sources) or all(
            compact(m[0]) in compact(content)
            for m in _EFFECTIVE_DATE_CLAIM.finditer(claim)
        )
    return True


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


def _unsupported_matrix(block: CandidateBlock) -> bool:
    if not block.markdown.lstrip(" `").startswith("ui:evidence-matrix"):
        return False
    rows = _widget_payload(block.markdown).get("rows")
    return isinstance(rows, list) and any(
        isinstance(cell, dict) and cell.get("status") == "supported"
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("cells"), list)
        for cell in row["cells"]
    )


_ITEM_MARK = re.compile(r"(?m)^\s*\(([一二三四五六七八九十0-9]{1,3})\)")
_ITEM_CLAIM = re.compile(
    r"(第[一二三四五六七八九十百千0-9]+条)第([一二三四五六七八九十0-9]{1,3})项[:, ]+([^。;\n]+)"
)


def _item_warning(claim: str, source: dict, content: str) -> str | None:
    """Only flag an explicit, single value found in a sibling numbered item."""
    if claim.count("项") != 1 or len(_ARTICLE.findall(claim)) != 1:
        return None
    match = _ITEM_CLAIM.search(claim.replace("**", ""))
    if not match or article_label(match[1]) != article_label(
        source.get("article") or ""
    ):
        return None
    if re.search(
        "并非|不是|误称|误传|假设|例如|本案|本例|题设|举例|如果|而非|是否|未规定|不包括|不适用|除外",
        claim,
    ):
        return None
    parts = _ITEM_MARK.split(content)
    labels = [article_label(n) for n in parts[1::2]]
    target = article_label(match[2])
    if (
        not target
        or target not in labels
        or len(labels) < 2
        or len(set(labels)) != len(labels)
    ):
        return None

    def numbers(text: str) -> set[tuple[Decimal, str]]:
        return {(Decimal(n), u) for n, u in _QUANTITY.findall(text)}

    claimed = numbers(match[3])
    items = parts[2::2]
    if (
        len(claimed) == 1
        and claimed.isdisjoint(numbers(parts[0]))
        and claimed.isdisjoint(numbers(items[labels.index(target)]))
        and any(claimed <= numbers(item) for item in items)
    ):
        value, unit = next(iter(claimed))
        return f"“{value}{unit}”见于同条其他项，未匹配{match[1]}第{match[2]}项，请核对项次和条件。"
    return None


_GENERIC_DOC_SHORTS = frozenset({"规定", "办法", "条例", "规则", "细则"})
_CASE_VALUE_CONTEXT = re.compile(
    r"(?:题设|用户提供|题中给出|已知(?:输入|条件)?|假设|本例|本题|本笔|您提供|你提供)"
)
_CASE_ENTITY_REF = re.compile(
    r"(?:Q[1-4]|第[一二三四]季度|甲|乙|丙|该公司|本公司|本笔|上述|三条数据|三家)"
)
_STATUTORY_VALUE_PREFIX = re.compile(
    r"(?:不得低于|不低于|低于|高于|超过|不少于|至少|至多|不超过|"
    r"上限|下限|最低(?:要求|比例)?|监管(?:要求|底线|标准)?|法定(?:要求|标准|下限|上限)?|"
    r"规定|要求|除外|阈值|标准)(?:为|是|:|：|[（(])?\s*$"
)
_FLOOR_PREFIX = re.compile(
    r"(?:最低(?:资本)?(?:要求|比例)|不得低于)[^。；，,、\n]{0,12}$"
)


def _is_case_value_context(prefix: str) -> bool:
    """True only when a value restates a user-provided case input, not a statutory rule."""
    clause = _SENTENCE_SPLIT.split(prefix)[-1]
    if _STATUTORY_VALUE_PREFIX.search(clause):
        return False
    return bool(
        _CASE_VALUE_CONTEXT.search(clause)
        or _CASE_ENTITY_REF.search(clause)
        or _CASE_RESTATE_PREFIX.search(clause)
    )


def _turn_other_quantities(
    sources: list[dict], turn_sources: dict[str, dict] | None
) -> dict[str, set[Decimal]]:
    if not turn_sources:
        return {}
    cited_contents = {s.get("content") or "" for s in sources}
    other: dict[str, set[Decimal]] = {}
    for src in turn_sources.values():
        raw = src.get("content") or ""
        if not raw or raw in cited_contents:
            continue
        for val, unit in _QUANTITY.findall(unicodedata.normalize("NFKC", raw)):
            other.setdefault(unit, set()).add(Decimal(val))
    return other


def _distinct_source_pct_sum(sources: list[dict], number: Decimal) -> bool:
    if len(sources) < 2:
        return False
    per_source: list[set[Decimal]] = []
    for src in sources:
        raw = src.get("content") or ""
        if not raw:
            continue
        pcts = {
            Decimal(val)
            for val, unit in _QUANTITY.findall(unicodedata.normalize("NFKC", raw))
            if unit == "%"
        }
        if pcts:
            per_source.append(pcts)
    return any(
        a + b == number
        for i in range(len(per_source))
        for j in range(i + 1, len(per_source))
        for a in per_source[i]
        for b in per_source[j]
    )


def _source_warnings(
    claim: str,
    sources: list[dict],
    *,
    widget: bool,
    facts: tuple[CalculationFact, ...] = (),
    question_values: set[tuple[Decimal, str]] | None = None,
    turn_sources: dict[str, dict] | None = None,
    derived_rates: set[tuple[str, Decimal]] | None = None,
) -> Iterator[str]:
    claim = unicodedata.normalize("NFKC", claim)
    content = "\n".join(s.get("content") or "" for s in sources)
    normalized_content: str | None = None

    def _normalized_content() -> str:
        nonlocal normalized_content
        if normalized_content is None:
            normalized_content = unicodedata.normalize("NFKC", content)
        return normalized_content

    articles = {
        article_label(label)
        for src in sources
        for label in (src.get("article") or "", *src.get("diff_articles", ()))
        if label
    }
    cross_refs_loaded = False
    for match in _ARTICLE.finditer(claim):
        label = article_label(match[0])
        if label not in articles and not _is_negated_article_mention(claim, match):
            if not cross_refs_loaded and content:
                # Include article labels explicitly cross-referenced in the cited text
                # itself (e.g. "除应当具备本条例第九条规定的条件外"), without exempting
                # unrelated or hallucinated article numbers.
                articles.update(
                    article_label(ref)
                    for ref in _ARTICLE.findall(_normalized_content())
                )
                cross_refs_loaded = True
            if label not in articles:
                yield f"“{match[0]}”未匹配所引条文，请核对条号。"

    numbers = "\n".join(s.get("document_number") or "" for s in sources)
    if mentioned := _DOCUMENT_NUMBER.findall(claim):
        known = compact(unicodedata.normalize("NFKC", numbers + "\n" + content))
        for number in mentioned:
            if compact(number) not in known:
                yield f"文号“{number}”未见于所引依据。"
    titles = {_title_key(s["document"]) for s in sources if s.get("document")}
    content_title_key: str | None = None
    for title in _DOCUMENT_TITLE.findall(claim):
        title_key = _title_key(title)
        if (
            titles
            and title_key not in titles
            # A short national-law title is not a different statute. Also allow a
            # bare type noun (e.g. 《规定》) only when a single cited document
            # ends with that exact noun (never matching trial suffixes like（试行）).
            and not (
                title.endswith("法")
                and len(title) >= 3
                and "中华人民共和国" + title_key in titles
            )
            and not (
                len(titles) == 1
                and title in _GENERIC_DOC_SHORTS
                and next(iter(titles)).endswith(title_key)
            )
        ):
            if content_title_key is None:
                content_title_key = _title_key(content)
            if title_key not in content_title_key:
                yield f"《{title}》与引用的制度名称不一致。"

    if widget or not content.strip():
        return
    # 仅比对同单位的明示数值，不据此判定推算、换算或中文数字的正误。

    if (
        len(sources) == 1
        and claim.count("项") == 1
        and len(_ARTICLE.findall(claim)) == 1
        and (warning := _item_warning(claim, sources[0], _normalized_content()))
    ):
        yield warning
    yield from deadline_warnings(claim, facts)
    claim_quantities = list(_QUANTITY.finditer(claim))
    if claim_quantities:
        quantities: dict[str, set[Decimal]] = {}
        for value, unit in _QUANTITY.findall(_normalized_content()):
            quantities.setdefault(unit, set()).add(Decimal(value.replace(",", "")))
        other_quantities: dict[str, set[Decimal]] | None = None
        derived = ratio_results(claim, question_values or set())
        for match in claim_quantities:
            value, unit = match.groups()
            number = Decimal(value.replace(",", ""))
            calculated = matches_calculation(claim, match, facts)
            if calculated is None and unit == "%":
                prefix = claim[: match.start()].replace("*", "").rstrip()
                if match.span() in derived and not _FLOOR_PREFIX.search(prefix):
                    continue
                # Restatements must name the same metric immediately before the value.
                if derived_rates and not re.search(
                    r"法定|最低|监管|要求|规定|标准|底线",
                    _SENTENCE_SPLIT.split(prefix)[-1],
                ):
                    metric = re.search(
                        r"([一-龥]{1,20}率)(?:为|是|=|:)?$",
                        prefix.rsplit("的是", 1)[-1],
                    )
                    if metric and (metric[1], number) in derived_rates:
                        continue
            # A case value is evidence for a restatement of the question only.
            # It must not validate an asserted rule, or override conflicting tools.
            if (
                calculated is None
                and question_values
                and (number, unit) in question_values
                and _is_case_value_context(claim[: match.start()])
            ):
                calculated = True
            if calculated is True or (
                calculated is None and number in quantities.get(unit, ())
            ):
                continue
            if (
                calculated is False
                or unit in quantities
                or any(f.unit == unit for f in facts)
            ):
                if calculated is None:
                    if other_quantities is None:
                        other_quantities = _turn_other_quantities(sources, turn_sources)
                    if number in other_quantities.get(unit, ()):
                        # Keep hard withdrawal (a number from another article still
                        # mis-attributes the claim), while telling the user it exists
                        # elsewhere in this turn's evidence.
                        yield f"“{value}{unit}”未匹配引用或测算结果（见于本轮其他已取依据），请核对引用标记。"
                        continue
                    clause_before = _SENTENCE_SPLIT.split(claim[: match.start()])[-1]
                    explicit_reserve_sum = bool(
                        re.search(
                            r"(?:含|加|加上)储备|储备资本后|含缓冲|缓冲后",
                            clause_before,
                        )
                    )
                    if (
                        unit == "%"
                        and (
                            explicit_reserve_sum
                            or not _FLOOR_PREFIX.search(claim[: match.start()])
                        )
                        and (
                            (
                                other_quantities.get("%")
                                and any(
                                    a + b == number
                                    for a in quantities.get("%", ())
                                    for b in other_quantities["%"]
                                )
                            )
                            or _distinct_source_pct_sum(sources, number)
                        )
                    ):
                        yield f"“{value}{unit}”未直接见于当前所引条文，请核对叠加计算及引用标记。"
                        continue
                yield f"“{value}{unit}”未匹配引用或测算结果，请核对数值或推算依据。"
    if len(sources) == 1 and named_floor_conflict(claim, sources[0]):
        yield "资本指标与原文对应项的最低要求不一致。"
    if len(sources) == 1 and re.search("以上|不少于|至少|不低于|≥|>=", claim):
        if strict_boundary(claim, content):
            yield "原文要求严格超过，不能把等于门槛也算在内。"
    obligation = _NEGATED_MANDATORY.sub("", _QUOTED_PHRASE.sub("", claim))
    if len(sources) == 1 and _CLAIM_MANDATORY.search(obligation):
        norm = _normalized_content()
        if _PERMISSIVE.search(norm) and not _SOURCE_MANDATORY.search(norm):
            yield "条文原文为授权性表述，答复中有强制性措辞，请核对适用条件。"
    if not any("requested_version_found" in src for src in sources):
        if not _validity_supported(claim, sources):
            yield "请核对制度时效或生效日期，所引条文不足以确认该表述。"


def _percentages(text: str) -> set[Decimal]:
    text = unicodedata.normalize("NFKC", text).replace("**", "")
    return {Decimal(number) for number, unit in _QUANTITY.findall(text) if unit == "%"}


def _cited_rates(
    blocks: list[CandidateBlock], fresh: dict[str, dict]
) -> dict[str, set[Decimal]]:
    """Keep each rate on its own cited article, not on the entire turn."""
    cited: dict[str, set[Decimal]] = {}
    for block in blocks:
        if block.is_ui_widget:
            continue
        for claim, markers in _claims(block):
            if markers and (values := _percentages(claim)):
                for alias in markers:
                    cited.setdefault(alias, set()).update(values)
    return {
        alias: values & _percentages(source["content"])
        for alias, values in cited.items()
        if (source := fresh.get(alias))
        and source.get("content")
        and not source.get("truncated")
    }


def _computed_metric_card(
    block: CandidateBlock | None,
    paragraphs: list[ChatParagraph],
    evidence: TurnEvidence,
    fresh: dict[str, dict],
    cited: set[str],
    question: str,
) -> ChatParagraph | None:
    """Rebuild from delivered arithmetic and cited formulas, never copy model verdicts."""
    derived: dict[str, set[Decimal]] = {}
    for paragraph in paragraphs:
        if not _FENCE.match(paragraph.text):
            for name, value in named_ratios(
                unicodedata.normalize("NFKC", paragraph.text), evidence.question_values
            ):
                derived.setdefault(name, set()).add(value)
    formulas = {
        m: source_ratios(fresh[m]["content"], question)
        for m in cited
        if m in fresh and fresh[m].get("content") and not fresh[m].get("truncated")
    }
    if block is None:
        items = [
            {"label": name, "value": f"{next(iter(values))}%"}
            for name, values in derived.items()
            if len(values) == 1
        ]
        if len(items) < 2:
            return None
    else:
        items = _widget_payload(block.markdown, strict=True).get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 4:
        return None
    rows = []
    for item in items:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(k), str) for k in ("label", "value")
        ):
            return None
        label = _MARKER.sub("", item["label"]).strip()
        value = unicodedata.normalize("NFKC", _MARKER.sub("", item["value"])).strip()
        if not re.fullmatch(r"\d{1,14}(?:\.\d{1,8})?\s*%", value):
            return None
        rate = Decimal(value[:-1])
        if derived.get(label) != {rate}:
            return None
        refs = (
            (_MARKER.findall("\n".join(_iter_json_strings(item))) or block.evidence_ids)
            if block
            else ()
        )
        supporting = [
            m
            for m, rates in formulas.items()
            if label in rates and (not refs or m in refs)
        ]
        if len(supporting) != 1 or abs(
            formulas[supporting[0]][label] - Fraction(rate)
        ) > Fraction(1, 200):
            return None
        rows.append({"label": label, "value": value})
    payload = json.dumps({"title": "按题设金额试算", "items": rows}, ensure_ascii=False)
    return ChatParagraph(text=f"```ui:metric-cards\n{payload}\n```", citations=[])


def _unbound_metric_rates(
    card: CandidateBlock, cited: dict[str, set[Decimal]], fresh: dict[str, dict]
) -> bool:
    """Only a veto: matching a cited value never creates a verified claim."""
    payload = _widget_payload(card.markdown)
    items = payload.get("items")
    if not isinstance(items, list):
        return False
    # Explicit per-item references take precedence over the surrounding prose.
    for item in items:
        if not isinstance(item, dict):
            continue
        text = "\n".join(_iter_json_strings(item))
        rates = _percentages(text)
        if not rates:
            continue
        if conflicting_boundary(text):
            return True
        aliases = _MARKER.findall(text) or card.evidence_ids or cited.keys()
        bound = {alias for alias in aliases if alias in cited}
        if not rates <= set().union(*(cited[a] for a in bound)):
            return True
        label, value = item.get("label"), item.get("value")
        if isinstance(label, str) and isinstance(value, str):
            content = "\n".join(fresh[a]["content"] for a in bound)
            if card_floor_conflict(
                _MARKER.sub("", label), _MARKER.sub("", value), content
            ):
                return True
    return False


def _widget_claims(block: CandidateBlock) -> Iterator[tuple[str, tuple[str, ...]]]:
    payload = _widget_payload(block.markdown)
    items = payload.get("items")
    if isinstance(items, list) and _MARKER.search(block.markdown):
        for item in items:
            text = "\n".join(_iter_json_strings(item))
            # Only visible markers already validated by _candidate_blocks can be used.
            markers = tuple(
                dict.fromkeys(
                    m for m in _MARKER.findall(text) if m in block.evidence_ids
                )
            )
            yield _MARKER.sub("", text), markers
        payload = {k: v for k, v in payload.items() if k != "items"}
    if payload:
        yield "\n".join(_iter_json_strings(payload)), block.evidence_ids


def _scoped_claims(
    claim: str, markers: tuple[str, ...], evidence: TurnEvidence
) -> Iterator[tuple[str, tuple[str, ...]]]:
    # A shared trailing group is not a licence to swap article-specific values.
    if len(markers) < 2 or len(_ARTICLE.findall(claim)) < 2:
        yield claim, markers
        return
    for sentence in _SENTENCE_SPLIT.split(claim):
        labels = {article_label(a) for a in _ARTICLE.findall(sentence)}
        scoped = tuple(
            m
            for m in markers
            if article_label(evidence.sources[m].get("article") or "") in labels
        )
        if sentence.strip():
            yield sentence, scoped or markers


def _is_harmless_uncited_claim(claim: str, *, has_block_citations: bool) -> bool:
    stripped = claim.strip()
    if not stripped or _HEADING_LINE.match(stripped):
        return True
    if any(
        pattern.search(stripped)
        for pattern in (
            _ARTICLE,
            _DOCUMENT_NUMBER,
            _DOCUMENT_TITLE,
            _QUANTITY,
            _NEW_RULE_CLAIM,
        )
    ):
        return False
    if _DANGLING_LEAD_IN.match(stripped):
        return True
    return has_block_citations and _DEDUCTIVE_TAIL.match(stripped) is not None


def _audit_warnings(
    block: CandidateBlock, evidence: TurnEvidence, numbers: dict[str, int] | None = None
) -> list[str]:
    notes = []
    if not block.is_ui_widget:
        notes.extend(
            fraction_warnings(_prose(block.markdown, lambda t: t, keep_code=False))
        )
    if evidence.has_diff and re.search(
        r"(?:原|旧|试行|修订前)[^。；\n]{0,16}(?:未设|未规定|没有|无对应|不存在)|首次(?:提出|引入|要求|规定)",
        block.markdown,
    ):
        notes.append(
            "条号差异不能证明旧版没有相应义务，请按主题复核旧版全文及迁移章节。"
        )
    if evidence.calculations and "缺口" in block.markdown and not block.is_ui_widget:
        prose = _prose(block.markdown, lambda t: _MARKER.sub("", t), keep_code=False)
        notes.extend(
            gap_warnings(
                unicodedata.normalize("NFKC", prose),
                evidence.calculations,
                table=block.is_table,
            )
        )
    if block.cleaned_markers:
        notes.append("已移除无效或超出上限的引用标记，请核对其余依据。")
    if block.is_ui_widget:
        if not block.evidence_ids and _unsupported_matrix(block):
            return ["证据矩阵标为有依据，但未关联具体引用。"]
        claims = _widget_claims(block)
    else:
        claims = _claims(block)
    scoped = (
        part
        for claim, markers in claims
        for part in _scoped_claims(claim, markers, evidence)
    )
    for claim, markers in scoped:
        if not markers and re.search(
            r"(?:行业|实务|业内|市场|普遍|多在|平均)[^。；\n]{0,60}\d+(?:\.\d+)?\s*[%％]",
            claim,
        ):
            notes.append("行业经验数值缺少统计来源，请另核对样本、期间与口径。")
        if not markers and not block.is_ui_widget:
            if evidence.sources and not _is_harmless_uncited_claim(
                claim, has_block_citations=bool(block.evidence_ids)
            ):
                notes.append("部分正文未标注制度引用，请单独核对。")
            continue
        sources = [evidence.sources[m] for m in markers]
        refs = "".join(f"[{numbers[m]}]" for m in markers) if numbers else ""
        if block.is_table or _LIST_ITEM.match(block.markdown):
            versions = [
                s
                for s in sources
                if "requested_version_found" in s and not s.get("diff_articles")
            ]
            if any(_version_conflict(claim, s) for s in versions):
                notes.append(
                    f"{refs} 版本冲突，请核对制度、适用期间及登记状态。".strip()
                )
            if (
                versions
                and len(versions) == len(sources)
                and claim.strip(" -*\n")
                and not re.search(
                    r"有效|废止|施行|生效|失效|修订|发布|颁布|登记|时效|版本", claim
                )
            ):
                excerpt = claim.strip().strip("“”")[:32]
                notes.append(
                    f"{refs} 版本登记不能证明“{excerpt}”，请另核对条文或章节。".strip()
                )
        facts = tuple(
            fact
            for fact in evidence.calculations
            if fact.basis in markers
            and (
                not fact.article
                or article_label(evidence.sources[fact.basis].get("article") or "")
                == fact.article
            )
        )
        for warning in _source_warnings(
            claim,
            sources,
            widget=block.is_ui_widget,
            facts=facts,
            question_values=evidence.question_values,
            turn_sources=evidence.sources,
            derived_rates=evidence.derived_rates,
        ):
            notes.append(f"{refs} {warning}" if refs else warning)
    return list(dict.fromkeys(notes))


def _pop_dangling_lead_in(paragraphs: list[ChatParagraph]) -> None:
    """移除因后续正文块被校验丢弃而悬空的短引导句（如“需要说明的几点：”）。"""
    while paragraphs:
        last = paragraphs[-1]
        stripped = last.text.strip()
        if (
            not last.citations
            and _DANGLING_LEAD_IN.match(stripped)
            and not _HEADING_LINE.match(stripped)
        ):
            paragraphs.pop()
        else:
            break


def _literal_conflict(
    block: CandidateBlock, numbers: dict[str, int], evidence: TurnEvidence
) -> tuple[str, str] | None:
    for claim, markers in _claims(block):
        if len(markers) != 1 or markers[0] not in numbers:
            continue
        source = evidence.sources[markers[0]]
        if source.get("truncated") or not source.get("content"):
            continue
        plain = _LIST_ITEM.sub("", claim.strip(), count=1)
        if issue := explicit_conflict(
            plain,
            source["content"],
            version=source.get("version"),
            document=source.get("document"),
        ):
            return issue
    return None


def _check_floor_table(
    block: CandidateBlock,
    paragraph: ChatParagraph,
    numbers: dict[str, int],
    fresh: dict[str, dict],
    checks: list[AnswerCheck],
) -> None:
    """A cell by itself has no metric. Only join a named minimum to its row.

    Never infer a common citation from another row, reinterpret an actual
    value as a legal floor, or replace an earlier conflict/edition warning.
    """

    def cells(line: str) -> list[str]:
        return _CELL_SEPARATOR.split(line.strip().removeprefix("|").removesuffix("|"))

    raw = block.markdown.splitlines()
    rendered = paragraph.text.splitlines()
    header = [cell.strip().strip("*") for cell in cells(raw[0])]
    if (
        len(raw) != len(rendered)
        or len(header) != 2
        or header[0] not in {"指标", "指标名称", "项目"}
        or header[1] not in {"最低要求", "最低比例", "下限", "最低线", "监管下限"}
    ):
        return
    for i in range(2, len(raw)):
        row = cells(raw[i])
        aliases = _MARKER.findall(raw[i])
        if len(row) != 2 or len(aliases) != 1:
            continue
        alias = aliases[0]
        source = fresh.get(alias)
        if (
            not source
            or not source.get("content")
            or source.get("truncated")
            or source.get("date_status_conflict")
            or alias not in numbers
        ):
            continue
        label, value = (_MARKER.sub("", cell).strip() for cell in row)
        if not card_floor_conflict(label, value, source["content"]):
            continue
        number = numbers[alias]
        if rendered[i] != _MARKER.sub(f"[{number}]", raw[i]):
            continue
        visible = cells(rendered[i])
        visible[1] = "请核对原文" + (f"[{number}]" if _MARKER.search(row[1]) else "")
        rendered[i] = "|" + "|".join(visible) + "|"
        checks.append(
            AnswerCheck(
                subject=label,
                state="conflict",
                citations=[number],
                detail=f"{label}的下限或比较方向与所引条文不一致，已撤下该值。",
            )
        )
    paragraph.text = "\n".join(rendered)


def _withhold_conflicts(
    block: CandidateBlock,
    paragraph: ChatParagraph,
    warnings: list[str],
    numbers: dict[str, int],
    checks: list[AnswerCheck],
    opposed: set[str],
    evidence: TurnEvidence,
    *,
    localized: bool = False,
) -> None:
    """Limited fallback, never a positive verdict on an open-ended analysis."""
    if block.is_ui_widget:
        return
    subject = next(
        (s for s in sorted(opposed) if mentions_outcome(s, block.markdown)), None
    )
    if subject:
        detail = (
            f"{subject}出现相反判断，已撤下相关表述。请核对是否为同一情形和适用口径。"
        )
    elif ("%" in block.markdown or "％" in block.markdown) and conflicting_boundary(
        _prose(block.markdown, lambda t: _MARKER.sub("", t), keep_code=False)
    ):
        subject = "门槛是否含本数"
        detail = (
            "下限表述与排除等于的说明相互矛盾，已撤下该判断。请核对原文是否包含本数。"
        )
    elif any("资本指标与原文" in n for n in warnings):
        subject = "各级资本充足率"
        detail = "所述最低要求与原文相应指标不一致，不能用同条其他指标的比例替代。"
    elif any("分数比较" in n or "与逐项测算不一致" in n for n in warnings):
        subject = "数值比较"
        detail = "比较结果与计算不一致，已撤下该判断。请核对分母、比较方向和缺口。"
    elif any("与披露发生年不一致" in n or "未匹配测算日期" in n for n in warnings):
        subject = "披露期限"
        detail = "所述期限与本轮测算不一致，已撤下该判断。请核对期间与报告类型。"
    elif any("授权性表述" in n for n in warnings):
        subject = "授权与强制义务"
        detail = "所引条文含授权性表述，不能据此认定存在强制义务。"
    elif any("严格超过" in n for n in warnings):
        subject = "门槛是否含本数"
        detail = "所引原文要求严格超过，等于该数值不满足这一条件。"
    elif numbers and (issue := _literal_conflict(block, numbers, evidence)):
        subject, detail = issue
    elif any("未匹配引用或测算结果" in n or "见于同条其他项" in n for n in warnings):
        subject = "数值与适用条款"
        detail = "该段数值与所引条款或本轮测算未能对应，已撤下该判断。请复核适用条件、单位及推算依据。"
    else:
        return
    # Recheck a table cell / list item on its own markers; do not remove a
    # correct neighbour or attach its sources to the withdrawn judgment.
    if not localized and (block.is_table or _LIST_ITEM.match(block.markdown)):
        original = block.markdown.splitlines()
        rendered = paragraph.text.splitlines()
        replacements = False
        if len(original) == len(rendered):
            for index, line in enumerate(original):
                if block.is_table and index < 2:
                    continue
                cells = _CELL_SEPARATOR.split(line) if block.is_table else [line]
                visible = (
                    _CELL_SEPARATOR.split(rendered[index])
                    if block.is_table
                    else [rendered[index]]
                )
                if len(cells) != len(visible):
                    continue
                for j, cell in enumerate(cells):
                    markers = tuple(m for m in _MARKER.findall(cell) if m in numbers)
                    local = CandidateBlock(cell, markers)
                    cited = {m: numbers[m] for m in markers}
                    item = ChatParagraph(text=visible[j], citations=[])
                    _withhold_conflicts(
                        local,
                        item,
                        _audit_warnings(local, evidence, cited),
                        cited,
                        checks,
                        opposed,
                        evidence,
                        localized=True,
                    )
                    if item.text != visible[j]:
                        prefix = _LIST_ITEM.match(visible[j])
                        visible[j] = (prefix[1] if prefix else "") + item.text
                        replacements = True
                rendered[index] = "|".join(visible)
            if replacements:
                paragraph.text = "\n".join(rendered)
                return
    if wrong := next((n for n in warnings if "未匹配所引条文" in n), None):
        detail = wrong[wrong.index("“") :] + detail
    refs = list(dict.fromkeys(numbers.values()))
    check = AnswerCheck(
        subject=subject,
        detail=detail,
        citations=refs,
        state="insufficient"
        if subject in {"数值与适用条款", "适用范围", "附加条件"}
        else "conflict",
    )
    if check not in checks:
        checks.append(check)
    paragraph.text = detail + "".join(f"[{n}]" for n in refs)


def _deliver_review(
    review: Review,
    evidence: TurnEvidence,
    citations: CitationBuilder,
    sources: dict,
    context: ChatContext,
) -> tuple[list[ChatParagraph], ChatResponse]:
    """Commit only the reconstructed answer; never patch a conflicting draft."""
    text = review.markdown
    warnings = evidence.tool_notes.copy()
    if "```ui:calculator\n" in text:
        # The optional trial card also needs the matching tool receipt. A
        # divergent tool input must not rewrite the question-bound table.
        text, sep, body = text.partition("```ui:calculator\n")
        payload = _widget_payload(sep + body, strict=True)
        if (
            payload
            and _calculation_card("ui:calculator", payload, evidence) is not None
        ):
            text += sep + body
        elif evidence.calculation_cards:
            warnings.append("工具输入与题设试算不一致，已撤下试算卡。")
            review.items.append(("试算卡输入", "conflict", warnings[-1], ()))
        text = text.rstrip()
    ids = {m: evidence.by_alias[m] for m in _MARKER.findall(text)}
    if ids:
        paragraph = citations.render(
            lambda numbers, _: _MARKER.sub(lambda m: f"[{numbers[m[1]]}]", text),
            ids,
            sources,
            preserve_structure=True,
        )
        if not paragraph:
            return [], insufficient()
    else:
        paragraph = ChatParagraph(text=text, citations=[])
    checks = review.checks(citations.last_numbers)
    paragraphs = [paragraph]
    for ref, widget in context.diff_widgets.items():
        if ref in ids.values():
            paragraphs.append(
                ChatParagraph(
                    text="```ui:version-diff\n"
                    + json.dumps(widget, ensure_ascii=False)
                    + "\n```",
                    citations=[],
                )
            )
    incomplete = any(c.state in ("insufficient", "conflict") for c in checks)
    if incomplete:
        warnings.extend(
            c.detail for c in checks if c.state in ("insufficient", "conflict")
        )
    return paragraphs, ChatResponse(
        as_of=context.as_of,
        checks=checks or None,
        status="partial" if incomplete else "answered",
        answer="\n\n".join(p.text for p in paragraphs),
        citations=paragraph.citations,
        evidence_review=review_evidence(
            paragraph.citations, warnings, as_of=context.as_of
        ),
    )


async def _supplement_missing_articles(
    blocks: list[CandidateBlock],
    request: ChatRequest,
    context: ChatContext,
    evidence: TurnEvidence,
    fresh: dict[str, dict],
    sources: dict,
    citations: CitationBuilder,
    session: AsyncSession,
    *,
    max_supplements: int = 3,
) -> tuple[list[CandidateBlock], dict[str, dict], dict]:
    """Deterministically fetch cited-doc adjacent articles omitted from tool calls.

    Strictly scoped to the exact (document_id, version_id) already cited in a
    single-document block; all claims are still fully verified against the
    fetched live clause text afterwards.
    """
    from app.agent.articles import ArticleArguments, get_basis_articles

    wanted: list[tuple[int, str, str, str, str]] = []
    seen_req: set[tuple[str, str]] = set()
    for idx, block in enumerate(blocks):
        if block.is_ui_widget or not block.evidence_ids:
            continue
        doc_keys = {
            (
                fresh[m]["document_id"],
                fresh[m]["version_id"],
                fresh[m]["document"],
            )
            for m in block.evidence_ids
            if m in fresh
            and fresh[m].get("document_id")
            and fresh[m].get("version_id")
            and not fresh[m].get("diff_articles")
        }
        if len(doc_keys) != 1:
            continue
        doc_id, ver_id, doc_title = next(iter(doc_keys))
        title_key = _title_key(doc_title)
        known = {
            article_label((fresh.get(m) or {}).get("article") or "")
            for m in block.evidence_ids
            if (fresh.get(m) or {}).get("article")
        }
        for m in block.evidence_ids:
            body = (fresh.get(m) or {}).get("content") or ""
            if body:
                known.update(
                    article_label(ref)
                    for ref in _ARTICLE.findall(unicodedata.normalize("NFKC", body))
                )
        existing_by_label = {
            article_label(s.get("article") or ""): alias
            for alias, s in fresh.items()
            if s.get("document_id") == doc_id
            and s.get("version_id") == ver_id
            and s.get("article")
        }
        for claim, _markers in _claims(block):
            norm_claim = unicodedata.normalize("NFKC", claim)
            mentioned_titles = {
                _title_key(t) for t in _DOCUMENT_TITLE.findall(norm_claim)
            }
            if mentioned_titles and any(
                tk != title_key
                and not (
                    tk.endswith("法")
                    and len(tk) >= 3
                    and "中华人民共和国" + tk == title_key
                )
                for tk in mentioned_titles
            ):
                continue
            for match in _ARTICLE.finditer(norm_claim):
                if _is_negated_article_mention(norm_claim, match):
                    continue
                label = article_label(match[0])
                if not label or label in known:
                    continue
                if label in existing_by_label:
                    wanted.append((idx, doc_id, ver_id, doc_title, label))
                    continue
                req_key = (doc_title, label)
                wanted.append((idx, doc_id, ver_id, doc_title, label))
                if req_key not in seen_req:
                    if len(seen_req) >= max_supplements:
                        break
                    seen_req.add(req_key)
    if not wanted:
        return blocks, fresh, sources

    fetched_by_key: dict[tuple[str, str], tuple[str, dict]] = {}
    for alias, src in fresh.items():
        if src.get("document_id") and src.get("version_id") and src.get("article"):
            fetched_by_key.setdefault(
                (src["document_id"], article_label(src["article"])), (alias, src)
            )
    new_ref_ids: set = set()
    if seen_req:
        req_list = [
            ArticleArguments(document=title, article=label) for title, label in seen_req
        ]
        rows = await get_basis_articles(
            req_list, request.document_ids, session, context
        )
        for row in rows:
            if row.get("error") or not row.get("evidence"):
                continue
            item = row["evidence"][0]
            if item.get("truncated"):
                continue
            visible = evidence.record(row)
            vis_items = visible.get("evidence") or []
            if not vis_items:
                continue
            alias = vis_items[0]["id"]
            orig_ref = evidence.by_alias.get(alias)
            if orig_ref is None:
                continue
            new_ref_ids.add(orig_ref)
            fetched_by_key[
                (item["document_id"], article_label(item.get("article") or ""))
            ] = (
                alias,
                evidence.sources[alias],
            )
    if new_ref_ids:
        loaded_new = await citations.load_sources(new_ref_ids)
        sources = {**sources, **loaded_new}
        fresh = fresh.copy()
        for ref, src in loaded_new.items():
            if alias := evidence.by_original.get(ref):
                if isinstance(src, ChatVersionReference):
                    continue
                target = evidence.sources[alias].copy()
                version = src.version
                target.update(
                    document_id=str(src.document.id),
                    version_id=str(version.id),
                    version=version.version_note,
                    expiry_date=version.expiry_date,
                    document=src.document.title,
                    document_number=version.document_number,
                    validity_status=version.validity_status,
                    effective_date=version.effective_date,
                    article=src.article,
                    content=src.content,
                )
                evidence.sources[alias] = target
                fresh[alias] = target

    additions_by_block: dict[int, list[str]] = {}
    for idx, doc_id, ver_id, _doc_title, label in wanted:
        entry = fetched_by_key.get((doc_id, label))
        if not entry:
            continue
        alias, target = entry
        if (
            alias not in fresh
            or fresh[alias].get("document_id") != doc_id
            or fresh[alias].get("version_id") != ver_id
        ):
            continue
        if alias not in blocks[idx].evidence_ids:
            additions_by_block.setdefault(idx, [])
            if alias not in additions_by_block[idx]:
                additions_by_block[idx].append(alias)

    if not additions_by_block:
        return blocks, fresh, sources

    updated_blocks = list(blocks)
    for idx, extra in additions_by_block.items():
        blk = updated_blocks[idx]
        matches = list(_MARKER.finditer(blk.markdown))
        suffix = "".join(f"[[{a}]]" for a in extra)
        if matches:
            pos = matches[-1].end()
            markdown = blk.markdown[:pos] + suffix + blk.markdown[pos:]
        else:
            markdown = blk.markdown + suffix
        updated_blocks[idx] = CandidateBlock(
            markdown=markdown,
            evidence_ids=(*blk.evidence_ids, *extra),
            cleaned_markers=blk.cleaned_markers,
        )
    return updated_blocks, fresh, sources


def _check_comparison_widget_articles(
    blocks: list[CandidateBlock],
    fresh: dict[str, dict],
    checks: list[AnswerCheck],
    warnings: list[str],
) -> None:
    """Flag ungrounded article labels inside uncited ui:comparison cards."""
    if not fresh:
        return
    known = {
        article_label(label)
        for s in fresh.values()
        for label in (s.get("article") or "", *s.get("diff_articles", ()))
        if label
    }
    for s in fresh.values():
        body = s.get("content") or ""
        if body:
            known.update(
                article_label(ref)
                for ref in _ARTICLE.findall(unicodedata.normalize("NFKC", body))
            )
    seen_warn: set[str] = set()
    for block in blocks:
        if not block.is_ui_widget or block.evidence_ids:
            continue
        kind = block.markdown.splitlines()[0].strip().lstrip("`~").strip().lower()
        if kind != "ui:comparison":
            continue
        payload = _widget_payload(block.markdown)
        text = unicodedata.normalize("NFKC", "\n".join(_iter_json_strings(payload)))
        for match in _ARTICLE.finditer(text):
            if _is_negated_article_mention(text, match):
                continue
            label = article_label(match[0])
            if label and label not in known and label not in seen_warn:
                seen_warn.add(label)
                detail = f"对比卡片中“{match[0]}”未匹配本轮所引条文，请核对条号。"
                warnings.append(detail)
                checks.append(
                    AnswerCheck(
                        subject="卡片条号",
                        state="conflict",
                        citations=[],
                        detail=detail,
                    )
                )


async def deliver(
    text: str,
    request: ChatRequest,
    context: ChatContext,
    evidence: TurnEvidence,
    session: AsyncSession,
) -> tuple[list[ChatParagraph], ChatResponse]:
    dropped_ui: list[str] = []
    blocks, missing = _candidate_blocks(text, evidence, dropped_ui=dropped_ui)
    evidence.question_values = {
        (Decimal(value.replace(",", "")), unit)
        for value, unit in _QUANTITY.findall(
            unicodedata.normalize("NFKC", request.question)
        )
    }
    evidence.derived_rates = set()
    for block in blocks:
        if not block.is_ui_widget and not _FENCE.match(block.markdown):
            evidence.derived_rates.update(
                named_ratios(
                    unicodedata.normalize("NFKC", block.markdown),
                    evidence.question_values,
                )
            )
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
    source_ids.update(context.diff_widgets)
    # A draft can omit a necessary basis, or cite only the supplement. Reload
    # all *turn-local* articles for closed questions in the same scoped batch.
    if not request.attachment_ids:
        source_ids.update(
            ref
            for alias, ref in evidence.by_alias.items()
            if alias in evidence.sources and isinstance(ref, int)
        )
    sources = await citations.load_sources(source_ids)
    fresh = {}
    # 以交付时仍已发布且在范围内的原文为准，避免快照过期或只核对截断片段。
    for ref, source in sources.items():
        if alias := evidence.by_original.get(ref):
            target = evidence.sources[alias] = evidence.sources[alias].copy()
            version = source.version
            changed = (
                str(source.document.id) != target.get("document_id")
                or str(version.id) != target.get("version_id")
                or source.document.title != target.get("document")
                or version.validity_status != target.get("validity_status")
                or str(version.effective_date) != str(target.get("effective_date"))
            )
            if isinstance(source, ChatVersionReference):
                changed |= target.get("version_note") != version.version_note or str(
                    target.get("published_date")
                ) != str(version.published_date)
            else:
                changed |= (
                    target.get("version") != version.version_note
                    or target.get("document_number") != version.document_number
                    or source.article != target.get("article")
                    or (
                        not target.get("truncated")
                        and source.content.strip() != target.get("content")
                    )
                )
            target.update(
                document_id=str(source.document.id),
                version_id=str(version.id),
                version=version.version_note,
                expiry_date=version.expiry_date,
                document=source.document.title,
                validity_status=version.validity_status,
                effective_date=version.effective_date,
                date_status_conflict=target.get("date_status_conflict")
                or (
                    bool(
                        (
                            version.effective_date
                            and version.effective_date > context.as_of
                            and version.validity_status != "unknown"
                        )
                        or (
                            version.expiry_date
                            and version.expiry_date <= context.as_of
                            and version.validity_status != "repealed"
                        )
                    )
                ),
            )
            if not target.get("diff_articles"):
                target["document_number"] = version.document_number
            if not isinstance(source, ChatVersionReference):
                target.update(article=source.article, content=source.content)
            # A changed, truncated or mixed snapshot cannot validate the draft,
            # even if another article in the same turn looks correct.
            fresh[alias] = (
                dict(target, truncated=True, date_status_conflict=True)
                if changed
                else target
            )

    if session is not None and not request.attachment_ids and sources:
        blocks, fresh, sources = await _supplement_missing_articles(
            blocks, request, context, evidence, fresh, sources, citations, session
        )

    review = None
    if not request.attachment_ids:
        review = calendar_review(
            request.question,
            fresh,
            context.as_of,
            evidence.calculations,
            evidence.calculation_cards,
        ) or review_question(request.question, fresh, context.as_of)
        if review is None:
            review = version_review(
                request.question,
                fresh,
                tuple(marker for block in blocks for marker in block.evidence_ids),
                {
                    evidence.by_original[ref]: widget
                    for ref, widget in context.diff_widgets.items()
                    if ref in evidence.by_original
                },
            )
    if review:
        return _deliver_review(review, evidence, citations, sources, context)

    paragraphs = []
    checks: list[AnswerCheck] = []
    opposed = contradictions(
        "\n".join(_MARKER.sub("", b.markdown) for b in blocks if not b.is_ui_widget)
    )
    verified_cards: set[str] = set()
    pending_metrics = []
    cited_rates = None
    rejected_card = False
    soft_warnings = evidence.tool_notes.copy()
    for block in blocks:
        if block.is_ui_widget:
            # 对比卡只接受工具给出的版本和原文，忽略模型抄写或自造的卡片。
            if block.markdown.lstrip(" `").startswith("ui:version-diff"):
                logger.info(
                    "chat_delivery_ui_widget_rejected kind=ui:version-diff reason=model_draft_ignored"
                )
                missing |= not context.diff_widgets
                continue
            kind = block.markdown.splitlines()[0].strip().lstrip("`~").strip().lower()
            if kind == "ui:metric-cards" and evidence.sources:
                if cited_rates is None:
                    cited_rates = _cited_rates(blocks, fresh)
                if _unbound_metric_rates(block, cited_rates, fresh):
                    pending_metrics.append(block)
                    continue
            if kind in ("ui:calculator", "ui:deadline"):
                card = _calculation_card(
                    kind, _widget_payload(block.markdown, strict=True), evidence
                )
                if card is None:
                    logger.info(
                        "chat_delivery_ui_widget_rejected kind=%s reason=tool_mismatch",
                        kind,
                    )
                    name = "测算" if kind == "ui:calculator" else "期限"
                    note = f"{name}卡片与本轮工具结果不匹配，未展示；请复核正文中的数值、单位和期间。"
                    soft_warnings.append(note)
                    paragraphs.append(ChatParagraph(text=note, citations=[]))
                    rejected_card = True
                    continue
                markdown = f"```{kind}\n{json.dumps(card, ensure_ascii=False)}\n```"
                verified_cards.add(markdown)
                block = CandidateBlock(markdown, _widget_ids(markdown, evidence))
            if not evidence.sources and _unsupported_matrix(block):
                logger.info(
                    "chat_delivery_ui_widget_rejected kind=%s reason=unsupported_matrix",
                    kind,
                )
                missing = True
                _pop_dangling_lead_in(paragraphs)
                continue
        if not block.evidence_ids:
            warnings = _audit_warnings(block, evidence)
            soft_warnings.extend(warnings)
            paragraph = ChatParagraph(text=block.markdown, citations=[])
            _withhold_conflicts(
                block, paragraph, warnings, {}, checks, opposed, evidence
            )
            paragraphs.append(paragraph)
            continue
        ids = {marker: evidence.by_alias[marker] for marker in block.evidence_ids}
        if paragraph := citations.render(
            partial(block.render, sources=evidence.sources),
            ids,
            sources,
            preserve_structure=block.preserves_structure,
            preserve_natural_version=_version_prose_consistent(block, evidence),
        ):
            if not paragraph.citations and any(
                paragraph.text == prior.text for prior in paragraphs
            ):
                continue
            warnings = _audit_warnings(block, evidence, citations.last_numbers)
            soft_warnings.extend(warnings)
            _withhold_conflicts(
                block,
                paragraph,
                warnings,
                citations.last_numbers,
                checks,
                opposed,
                evidence,
            )
            if block.is_table:
                _check_floor_table(
                    block, paragraph, citations.last_numbers, fresh, checks
                )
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
    for ref, payload in context.diff_widgets.items():
        widget = f"```ui:version-diff\n{json.dumps(payload, ensure_ascii=False)}\n```"
        if any(p.text == widget for p in paragraphs):
            continue
        if card := citations.render(
            lambda _ids, _versions: widget, {ref: ref}, sources
        ):
            paragraphs.append(card)
    if not paragraphs:
        return [], insufficient()
    _check_comparison_widget_articles(blocks, fresh, checks, soft_warnings)
    # Require a live, cited formula and a matching delivered equation for
    # each row. Unrelated missing evidence still leaves the answer partial.
    if (
        not pending_metrics
        and len(evidence.derived_rates) >= 2
        and not evidence.calculation_cards
        and not any(p.text.startswith("```ui:metric-cards") for p in paragraphs)
    ):
        pending_metrics.append(None)
    for pending in pending_metrics:
        refs = {
            evidence.by_original[key]
            for key in citations.citations
            if key in evidence.by_original
        }
        if not any(check.state == "conflict" for check in checks):
            rebuilt = _computed_metric_card(
                pending, paragraphs, evidence, fresh, refs, request.question
            )
            if rebuilt:
                paragraphs.append(rebuilt)
                continue
        if pending is None:
            continue
        logger.info(
            "chat_delivery_ui_widget_rejected kind=ui:metric-cards reason=unbound_metric_rates"
        )
        note = "指标卡中的百分比未能与本轮带引用的正文及原文对应，未展示该卡片。"
        soft_warnings.append(note)
        paragraphs.append(ChatParagraph(text=note, citations=[]))
        rejected_card = True
    # Auto-append a unique, basis-complete calculator or retention-span card when
    # the model followed the prompt and omitted the UI fence. Skip if any card
    # or fence failed validation, citations are partial, or a conflict exists.
    if (
        evidence.calculation_cards
        and not (rejected_card or dropped_ui or missing or citations.partial)
        and not any(c.state == "conflict" for c in checks)
    ):
        if selected := _auto_calculation_card(evidence):
            kind, card, calc_kind = selected
            if not any(p.text.lstrip().startswith(f"```{kind}\n") for p in paragraphs):
                widget = f"```{kind}\n{json.dumps(card, ensure_ascii=False)}\n```"
                verified_cards.add(widget)
                paragraphs.append(ChatParagraph(text=widget, citations=[]))
                logger.info(
                    "chat_delivery_calc_card_auto_appended kind=%s calc_kind=%s",
                    kind,
                    calc_kind or "",
                )
    elif evidence.calculation_cards:
        logger.info(
            "chat_delivery_calc_card_skipped reason=delivery_guard count=%d",
            len(evidence.calculation_cards),
        )
    # Marker cleanup or a malformed outer code block can expose a new fence.
    # Trust only whole paragraphs produced by the successful binding above.
    for paragraph in paragraphs:
        if paragraph.text not in verified_cards and _CARD_OPEN.search(paragraph.text):
            kind = _ui_fence_kind(_CARD_OPEN.search(paragraph.text)[0])
            logger.info(
                "chat_delivery_ui_widget_rejected kind=%s reason=unverified_card_downgraded",
                kind,
            )
            paragraph.text = _CARD_OPEN.sub("```json", paragraph.text)
            rejected_card = True
            soft_warnings.append("测算卡片格式异常，未核验内容仅按普通代码展示。")
    # A single current article can reveal a specific missing condition, but
    # cannot prove that an open-ended question is fully covered.
    if (
        not request.attachment_ids
        and not (checks or missing or rejected_card or citations.partial)
        and len(citations.citations) == 1
    ):
        ref, citation = next(iter(citations.citations.items()))
        source = (
            fresh.get(evidence.by_original.get(ref)) if isinstance(ref, int) else None
        )
        if (
            source
            and not source.get("truncated")
            and not source.get("date_status_conflict")
            and source.get("validity_status") == "effective"
            and (
                gap := coverage_gap(
                    request.question,
                    "\n".join(
                        p.text
                        for p in paragraphs
                        if not p.text.lstrip().startswith("```")
                    ),
                    source["content"],
                )
            )
        ):
            subject, detail = gap
            checks.append(
                AnswerCheck(
                    subject=subject,
                    detail=detail,
                    citations=[citation.number],
                    state="insufficient",
                )
            )
            paragraphs.append(
                ChatParagraph(text=f"{detail}[{citation.number}]", citations=[])
            )
    # An intercepted claim cannot be reported as a fully answered request.
    status = (
        "partial"
        if missing or citations.partial or rejected_card or checks
        else "answered"
    )
    if missing or citations.partial:
        if not any(p.text == _EVIDENCE_GAP for p in paragraphs):
            paragraphs.append(ChatParagraph(text=_EVIDENCE_GAP, citations=[]))
        soft_warnings.append("部分引用未通过核对，或未找到所问版本。")
    delivered_citations = list(citations.citations.values())
    # Clients predating per-claim checks still need the actionable limitation.
    soft_warnings.extend(
        check.detail for check in checks if check.state in ("conflict", "insufficient")
    )
    review = (
        review_evidence(delivered_citations, soft_warnings, as_of=context.as_of)
        if evidence.queried or status == "partial" or delivered_citations
        else None
    )
    return paragraphs, ChatResponse(
        as_of=context.as_of if (review is not None or checks) else None,
        status=status,
        checks=checks or None,
        answer="\n\n".join(paragraph.text for paragraph in paragraphs),
        citations=delivered_citations,
        evidence_review=review,
    )


async def truncated_delivery(
    text: str,
    request: ChatRequest,
    context: ChatContext,
    evidence: TurnEvidence,
    session: AsyncSession,
) -> tuple[list[ChatParagraph], ChatResponse]:
    """Only salvage complete, cited prose before an unfinished optional UI block."""
    note = "生成内容达到输出上限，已省略截断部分。请缩小问题范围后重试。"
    paragraphs = []
    response = ChatResponse(
        status="partial", answer="", citations=[], as_of=context.as_of
    )
    if (
        isinstance(text, str)
        and len(text) <= 16_000
        and not _CONTROL_CHAR.search(text)
        and not _TOOL_TAG.search(text)
    ):
        dropped: list[str] = []
        _markdown_blocks(text, dropped_ui=dropped)
        if dropped:
            evidence.tool_notes.append(note)
            reviewed, result = await deliver(text, request, context, evidence, session)
            if result.citations:
                paragraphs, response = reviewed, result
    paragraphs.append(ChatParagraph(text=note, citations=[]))
    response = response.model_copy(
        update={"answer": "\n\n".join(p.text for p in paragraphs), "status": "partial"}
    )
    return paragraphs, response
