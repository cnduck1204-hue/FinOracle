"""Turn-local calculation provenance. None of these values are statutory text."""

import operator
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from app.agent.articles import article_label
from app.agent.calculator import SOLVENCY_LIMITS, _display_percentage
from app.rag.parsing.text_utils import compact


@dataclass(frozen=True)
class CalculationFact:
    kind: str
    role: str
    value: Decimal | str
    unit: str
    basis: str
    metric: str = ""
    article: str | None = None
    exact: Fraction | None = None


_DATE = re.compile(r"(?<!\d)(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})(?!\d)日?")
_METRIC = re.compile("核心一级|一级|总资本|资本总额|风险加权资产|核心偿付|综合偿付")
_KEYS = {
    "核心一级": "cet1",
    "一级": "tier1",
    "总资本": "total",
    "资本总额": "total",
    "风险加权资产": "rwa",
    "核心偿付": "core",
    "综合偿付": "actual",
}
_MONEY = {"亿元", "万元", "元"}


def calculation_facts(
    result: dict, sources: dict[str, dict]
) -> Iterator[CalculationFact]:
    ids = result.get("evidence_ids") or [s["id"] for s in result.get("evidence", [])]
    for marker in dict.fromkeys(ids):
        if marker not in sources:
            continue
        kind = result.get("kind")
        if kind == "overdue_classification":
            days = result.get("overdue_days")
            if type(days) is not int or days < 0:
                continue
            # The calculator loads several neighboring articles. Bind only the
            # condition that actually matched, never an incidental threshold.
            article = article_label(sources[marker].get("article") or "")
            for rule in result.get("matched_rules", []):
                if (
                    article
                    and article_label(rule.get("rule", "").split("条")[0] + "条")
                    == article
                    and f"逾期{days}天" in compact(rule.get("condition", ""))
                ):
                    yield CalculationFact(
                        kind, "input", Decimal(days), "天", marker, article=article
                    )
        elif kind == "deadline":
            if due := result.get("annual_due_in_calendar_year"):
                yield CalculationFact(
                    kind,
                    "calendar",
                    due["deadline"],
                    "日期",
                    marker,
                    f"annual:{due['report_year']}",
                )
            for field in (
                "interim_report_deadline",
                "annual_report_deadline",
                "earliest_end_date",
            ):
                if value := result.get(field):
                    yield CalculationFact(kind, "result", value, "日期", marker, field)
        elif kind in ("capital_adequacy", "solvency"):
            unit = result.get("unit", "")
            widget = result.get("widget") or {}
            inputs = result.get("inputs") or widget.get("inputs") or {}
            for name, value in inputs.items():
                if value is not None and unit in _MONEY:
                    yield CalculationFact(
                        kind, "input", Decimal(str(value)), unit, marker, name
                    )
            for metric in result.get("metrics") or []:
                if not isinstance(metric, dict) or metric.get("value_pct") is None:
                    continue
                name = (metric.get("key") or "").removesuffix("_ratio")
                name = {
                    "core_solvency": "core",
                    "comprehensive_solvency": "actual",
                }.get(name, name)
                shown = Decimal(str(metric["value_pct"]))
                exact = None
                base = inputs.get("minimum" if kind == "solvency" else "rwa")
                if base and inputs.get(name) is not None and Decimal(str(base)) > 0:
                    exact = Fraction(str(inputs[name])) * 100 / Fraction(str(base))
                    # Old calculator receipts may have rounded across a review line.
                    if kind == "solvency" and name in ("core", "actual"):
                        limits = SOLVENCY_LIMITS[name]
                        if any((shown >= t) != (exact >= t) for t in limits):
                            shown = Decimal(str(_display_percentage(exact, *limits)))
                elif metric.get("exact_pct_fraction"):
                    exact = Fraction(metric["exact_pct_fraction"])
                yield CalculationFact(kind, "result", shown, "%", marker, name, exact=exact)
                if "with_buffer_pct" not in metric:
                    continue
                limit = Decimal(str(metric["with_buffer_pct"]))
                yield CalculationFact(kind, "combined", limit, "%", marker, name)
                if inputs.get("rwa") and inputs.get(name) is not None:
                    rwa = Decimal(str(inputs["rwa"]))
                    numerator = Decimal(str(inputs[name]))
                    gap = max(Decimal(0), rwa * limit / 100 - numerator)
                    yield CalculationFact(kind, "gap", gap, unit, marker, name)
                    yield CalculationFact(
                        kind, "gap", gap * 100 / rwa, "个百分点", marker, name
                    )
                    if metric.get("minimum_pct") is not None:
                        minimum = Decimal(str(metric["minimum_pct"]))
                        min_gap = rwa * minimum / 100 - numerator
                        if min_gap > 0:
                            yield CalculationFact(
                                kind, "min_gap", min_gap, unit, marker, name
                            )
                            yield CalculationFact(
                                kind,
                                "min_gap",
                                min_gap * 100 / rwa,
                                "个百分点",
                                marker,
                                name,
                            )


def deadline_warnings(claim: str, facts: tuple[CalculationFact, ...]) -> Iterator[str]:
    dates = [f for f in facts if f.unit == "日期"]
    if not dates:
        return
    start = 0
    for match in _DATE.finditer(claim):
        prefix = claim[start : match.start()]
        start = match.end()
        if not re.search(
            r"披露|截止|最晚|期限|到期|保存至|年报|年度报告|中报|中期报告", prefix
        ):
            continue
        if re.match(r"(?:起)?(?:生效|施行|发布)", claim[start:]):
            continue
        reports = re.findall("半年报|中期报告|中报|年度报告|年报", prefix)
        field = ""
        if reports:
            field = (
                "annual_report_deadline"
                if reports[-1] in ("年报", "年度报告")
                else "interim_report_deadline"
            )
        y, m, d = map(int, match.groups())
        calendar = re.search(r"(\d{4})年内(?:应|须)?披露", prefix)
        if field == "annual_report_deadline" and calendar:
            period = re.search(r"(\d{4})年(?:度)?(?:的)?(?:年报|年度报告)", prefix)
            candidates = [
                f
                for f in dates
                if f.role == "calendar" and str(f.value).startswith(calendar[1] + "-")
            ]
            if candidates:
                if not any(
                    f.value == f"{y:04}-{m:02}-{d:02}"
                    and (not period or f.metric == f"annual:{period[1]}")
                    for f in candidates
                ):
                    yield f"“{match[0]}”与披露发生年不一致，请核对报告所属年度。"
                continue
        if not any(
            f.role == "result"
            and (not field or f.metric == field)
            and f.value == f"{y:04}-{m:02}-{d:02}"
            for f in dates
        ):
            yield f"“{match[0]}”未匹配测算日期，请核对期间及报告类型。"


def matches_calculation(
    claim: str, match: re.Match[str], facts: tuple[CalculationFact, ...]
) -> bool | None:
    """True/False for a recognized calculation context; None for statutory lookup."""
    before = compact(
        claim[max(0, match.start() - 48) : match.start()].replace("**", "")
    )
    after = compact(claim[match.end() : match.end() + 16].replace("**", ""))
    number, unit = match.groups()
    if unit == "%" and (
        formula := re.search(
            r"(?<![\d.])(\d+(?:\.\d+)?)(%\+|/|÷)(\d+(?:\.\d+)?)(%)?=$", before
        )
    ):
        a, op, b, pct = formula.groups()
        if op == "%+" and pct:
            return Decimal(a) + Decimal(b) == Decimal(number)
        if op != "%+" and not pct and facts:
            operands = {
                f.value for f in facts if f.role == "input" and f.unit in _MONEY
            }
            return (
                Decimal(b) > 0
                and Fraction(number) * Fraction(b) == Fraction(a) * 100
                and {Decimal(a), Decimal(b)} <= operands
            )
    if not facts:
        return None
    clause = re.split(r"[。；;：:！？!?\n]", before)[-1]
    if re.search(
        r"(?:上限|下限|期限|阈值|标准|最低(?:要求|比例)?|超过|至少|至多|不满|大于|小于|[<>≤≥])(?:为|是|:)?$",
        clause,
    ) or re.match(
        r"(?:内|以内|以上|以下|(?:为|是|即)(?:法定)?(?:上限|阈值|期限|标准))", after
    ):
        return None
    if re.search(r"(?:逾期|拖欠|天数)(?:了|为|是|仅|:)?$", clause) or (
        unit == "天"
        and (
            re.search("(?:本例|本案|实际|测算)$", clause)
            or re.match("在|属于|处于|落在|未超过|不超过", after)
        )
    ):
        relevant = [f for f in facts if f.kind == "overdue_classification"]
    elif unit in _MONEY or unit == "个百分点":
        role = (
            "gap"
            if unit == "个百分点"
            or re.search(r"(缺口|差|不足|补足|补充)[^,。;]{0,10}$", clause)
            else "input"
        )
        relevant = [f for f in facts if f.unit in _MONEY or f.unit == "个百分点"]
        if relevant:
            if (
                role == "gap"
                and re.search(r"最低(?:资本)?(?:要求|比例)|基础", clause)
                and not re.search(r"储备|缓冲|附加|合计|含储备", clause)
            ):
                relevant = [f for f in relevant if f.role == "min_gap"] or [
                    f for f in relevant if f.role == "gap"
                ]
            else:
                relevant = [f for f in relevant if f.role == role]
            if not relevant:
                return False
    elif unit == "%":
        relevant = [f for f in facts if f.unit == unit]
        if (
            not re.search("实际|测算", clause)
            and re.search(
                r"含储备|合计|加总|含缓冲|加储备|储备(?:资本)?(?:要求)?后(?:为|是|达)?",
                clause,
            )
            and not re.search(r"储备(?:资本)?(?:要求)?(?:为|是)?$", clause)
        ):
            relevant = [f for f in relevant if f.role == "combined"]
        elif re.search("实际|测算|计算|=", clause):
            relevant = [f for f in relevant if f.role == "result"]
        elif (
            not re.search(
                r"(?:不得低于|不低于|低于|高于|超过|不少于|至少|至多|不超过|"
                r"上限|下限|阈值|标准|监管要求|监管底线|重点核查|最低|[<>≤≥])(?:为|是|:)?$",
                clause,
            )
            and re.search(
                r"(?:本公司|该公司|本行|该行|本例|两项|三项|甲公司|乙公司|分别|结果|得出|折合|达到|核算出)",
                clause,
            )
        ):
            results = [f for f in relevant if f.role == "result"]
            label_text = re.sub(
                r"由(?:核心一级|一级|二级|其他一级)资本(?:工具|来)?满足", "", clause
            )
            labels = _METRIC.findall(re.split(r"[、,，。;；]", label_text)[-1])
            claimed = Decimal(number)
            if any(
                (not labels or not f.metric or f.metric == _KEYS[labels[-1]])
                and f.unit == unit
                and (f.value == claimed or f.exact == claimed)
                for f in results
            ):
                return True
            return None
        else:
            return None
    else:
        return None
    if not relevant:
        return None
    label_text = re.sub(
        r"由(?:核心一级|一级|二级|其他一级)资本(?:工具|来)?满足", "", clause
    )
    labels = _METRIC.findall(re.split(r"[、,，。;；]", label_text)[-1])
    claimed = Decimal(number)
    return any(
        (not labels or not f.metric or f.metric == _KEYS[labels[-1]])
        and f.unit == unit
        and (f.value == claimed or f.exact == claimed)
        for f in relevant
    )


_GAP_LABEL = r"(?:核心一级|一级)(?:资本)?(?:充足率)?|总资本(?:充足率)?|资本充足率"
_GAP_UNITS = r"个百分点|亿元|万元|元"
_GAP_LIST = re.compile(
    rf"(?:((?:{_GAP_LABEL})(?:、(?:{_GAP_LABEL})){{1,2}})(?:的)?)?"
    rf"缺口(?:分别)?(?:为|约|各为)?(\d+(?:\.\d+)?(?:、\d+(?:\.\d+)?)+)({_GAP_UNITS})"
)


def gap_warnings(
    text: str, facts: list[CalculationFact], *, table: bool
) -> Iterator[str]:
    """Only compare like units and explicit row/series labels; never change prose."""
    gaps: dict[tuple[str, str], set] = {}
    for fact in facts:
        if fact.kind == "capital_adequacy" and fact.role == "gap":
            gaps.setdefault((fact.metric, fact.unit), set()).add(fact.value)
    if not gaps or any(len(values) != 1 for values in gaps.values()):
        return

    def mismatch(label: str, value: str, unit: str) -> bool:
        key = (
            "cet1"
            if label.startswith("核心一级")
            else "tier1"
            if label.startswith("一级")
            else "total"
        )
        expected = gaps.get((key, unit))
        return bool(expected and Decimal(value) not in expected)

    text = re.sub(r"[ \t*]", "", text)
    for labels, series, unit in _GAP_LIST.findall(text):
        values = series.split("、")
        if labels:
            order = labels.split("、")
            if len(order) == len(values) == len(set(order)):
                for label, value in zip(order, values, strict=True):
                    if mismatch(label, value, unit):
                        yield f"{label}缺口“{value}{unit}”与逐项测算不一致，请核对指标顺序及口径。"
        elif unit == "个百分点":
            expected = [next(iter(v)) for (_, u), v in gaps.items() if u == unit]
            if len(expected) == len(values) and sorted(map(Decimal, values)) != sorted(
                expected
            ):
                yield "缺口序列与逐项测算不一致，请核对各指标的实际值与适用门槛之差。"
    if not table or "\\|" in text or len(text.splitlines()) < 3:
        return
    header, _, *rows = [s.strip("|").split("|") for s in text.splitlines()]
    for col, title in enumerate(header):
        column = re.fullmatch(rf"缺口(?:\(({_GAP_UNITS})\))?", title)
        if not column:
            continue
        for row in rows:
            if len(row) != len(header) or not re.fullmatch(_GAP_LABEL, row[0]):
                continue
            cell = re.fullmatch(rf"(\d+(?:\.\d+)?)({_GAP_UNITS})?", row[col])
            if (
                cell
                and (unit := cell[2] or column[1])
                and mismatch(row[0], cell[1], unit)
            ):
                yield f"表格中{row[0]}缺口“{cell[1]}{unit}”与逐项测算不一致，请核对口径。"


_COMPARISONS = {
    "=": operator.eq,
    "<": operator.lt,
    ">": operator.gt,
    "≤": operator.le,
    "≥": operator.ge,
    "<=": operator.le,
    ">=": operator.ge,
}
_FRACTIONS = re.compile(
    r"(?<![\d./-])(\d{1,18})\s*/\s*(\d{1,18})\s*(<=|>=|[=<>≤≥])\s*(\d{1,18})\s*/\s*(\d{1,18})(?![\d./])"
)


def fraction_warnings(text: str) -> Iterator[str]:
    """Exact comparison only; never infer a statutory threshold from an equation."""
    for match in _FRACTIONS.finditer(text):
        a, b, op, c, d = match.groups()
        if (
            not int(b)
            or not int(d)
            or not _COMPARISONS[op](int(a) * int(d), int(c) * int(b))
        ):
            yield f"分数比较“{match[0]}”不成立，请核对比例及达标结论。"
