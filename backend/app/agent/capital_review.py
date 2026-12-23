"""Bounded bank capital scenario: inputs from the question, lines from full articles.

A reproducible general-case comparison is not a finding about this bank. Never
use the draft, calculator defaults or retrieved scores to fill in missing facts.
"""

import json
import re
import unicodedata
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.regulatory_decisions import _fmt
from app.agent.regulatory_evidence import BANK, verified_basis

_Check = tuple[str, str, str, tuple[str, ...]]
_MIN, _RESERVE = "第二十六条", "第二十七条"
_CAPITAL = {
    "核心一级资本净额": "核心一级",
    "一级资本净额": "一级",
    "资本净额": "总资本",
}
_RWA = "风险加权资产"
_UNITS = {"亿元": 1, "万元": 10_000, "元": 100_000_000}
_BANK = re.compile(
    r"(?:某|一家)?(第[一二三123]档)?商业银行(?:为(第[一二三123]档))?[:,]?"
)
_AMOUNT = re.compile(
    r"(核心一级资本净额|一级资本净额|总?资本净额|风险加权资产)(?:为|是|:)?"
    r"(?:([0-9]{1,18}(?:\.[0-9]{1,18})?)(亿元|万元|元)|未知|未提供|不详)"
)
_ASK = re.compile(
    r"(?:请问|请|并|分别|测算|计算|各级|三项|资本充足率|判断|能否|是否|同时|满足|达到|"
    r"最低资本要求|最低要求|和|及|与|储备资本要求|储备要求|[、,;。?])+"
)


def _scenario(question: str) -> tuple[str, dict[str, Fraction]] | None:
    # Consume the whole question. Don't silently discard a second case, a
    # negation, a requested edition, a qualifier on an amount or a custom buffer.
    text = unicodedata.normalize("NFKC", question)
    if re.search(r"[0-9.]\s+[0-9.]", text):
        return None
    text = "".join(text.split())
    bank = _BANK.match(text)
    if not bank or all(bank.groups()):
        return None
    clauses = re.split(r"[,、;。]", text[bank.end() :])
    values = {}
    seen = set()
    for i, clause in enumerate(clauses):
        item = _AMOUNT.fullmatch(clause)
        if not item:
            break
        key, number, unit = item.groups()
        key = key.removeprefix("总")
        if key in seen:
            return None
        seen.add(key)
        if number is not None:
            values[key] = Fraction(number) / _UNITS[unit]
    else:
        return None
    ask = ",".join(clauses[i:])
    if not (
        seen
        and _ASK.fullmatch(ask)
        and "资本充足率" in ask
        and "储备" in ask
        and "最低" in ask
    ):
        return None
    return bank[1] or bank[2] or "", values


def _card(values: dict[str, Fraction], reserve: Fraction) -> str | None:
    # The legacy widget uses floats. Leave high-precision cases in the table;
    # delivery must also bind this payload to the same turn's tool receipt.
    if any(n >= 2**53 or Fraction(str(float(n))) != n for n in values.values()):
        return None
    args = CalculateArguments(
        kind="capital_adequacy",
        cet1_capital=float(values["核心一级资本净额"]),
        tier1_capital=float(values["一级资本净额"]),
        total_capital=float(values["资本净额"]),
        risk_weighted_assets=float(values[_RWA]),
        conservation_buffer_pct=float(reserve),
    )
    card = calculate_regulatory_ratio(args)["widget"]
    return f"```ui:calculator\n{json.dumps(card, ensure_ascii=False)}\n```"


def _percentages(source: dict) -> list[Fraction]:
    # Only called after the complete edition and article fingerprint match.
    text = "".join(unicodedata.normalize("NFKC", source["content"]).split())
    return [Fraction(value) for value in re.findall(r"(\d+(?:\.\d+)?)%", text)]


def _trial(
    values: dict[str, Fraction], floors: dict[str, Fraction], reserve: Fraction | None
) -> tuple[str, str, bool, bool]:
    headers = ["资本层级", "试算充足率"]
    if floors:
        headers.append("最低线")
    if reserve is not None:
        headers.extend(["含储备线", "缺口（亿元）"])
    rows = [headers, ["---"] * len(headers)]
    calculations = []
    below_minimum = below_combined = False
    rwa = values[_RWA]
    for key, label in _CAPITAL.items():
        if key not in values:
            continue
        amount = values[key]
        ratio = amount * 100 / rwa
        lines = (floors[key],) if floors else ()
        if reserve is not None:
            lines += (floors[key] + reserve,)
        shown = _fmt(ratio, lines=lines or (0,)) + "%"
        detail = f"{label} {_fmt(amount)} ÷ {_fmt(rwa)}，折合{shown}"
        row = [label, shown]
        for line in lines:
            row.append(("达到" if ratio >= line else "低于") + f"{_fmt(line)}%")
        if floors:
            below_minimum |= ratio < floors[key]
            detail += (
                f"，{'低于' if ratio < floors[key] else '不低于'}{_fmt(floors[key])}%"
            )
        if reserve is not None:
            target = floors[key] + reserve
            below_combined |= ratio < target
            row.append(_fmt(max(Fraction(0), rwa * target / 100 - amount)))
        calculations.append(detail)
        rows.append(row)
    table = "\n".join("| " + " | ".join(row) + " |" for row in rows)
    return table, "；".join(calculations) + "。", below_minimum, below_combined


def capital_review(
    question: str, sources: dict[str, dict], as_of: date
) -> tuple[str, list[_Check]] | None:
    scenario = _scenario(question)
    if scenario is None:
        return None
    tier, values = scenario
    rwa = values.get(_RWA)
    if not rwa:
        detail = "请提供大于零的风险加权资产作为分母，不能按零试算。"
        return detail, [("试算分母", "insufficient", detail, ())]
    amounts = [values[k] for k in _CAPITAL if k in values]
    if amounts != sorted(amounts):
        detail = "资本层级金额顺序异常，请核对核心一级资本净额、一级资本净额和资本净额是否同口径。"
        return detail, [("资本层级", "conflict", detail, ())]
    if not amounts:
        detail = "请补充各级资本净额，不能用风险加权资产代替分子。"
        return detail, [("试算分子", "insufficient", detail, ())]

    third = tier in ("第三档", "第3档")
    minimum = None if third else verified_basis(BANK, (_MIN,), sources, as_of)
    combined = (
        verified_basis(BANK, (_MIN, _RESERVE), sources, as_of) if minimum else None
    )
    checks: list[_Check] = []
    notes = []
    floors = {}
    reserve = None
    markers = ""
    if minimum:
        alias = minimum.references[_MIN]
        markers = f"[[{alias}]]"
        floors = dict(zip(_CAPITAL, _percentages(sources[alias]), strict=True))
        if combined:
            alias = combined.references[_RESERVE]
            markers += f"[[{alias}]]"
            (reserve,) = _percentages(sources[alias])
            sums = "、".join(
                f"{_fmt(v)}% + {_fmt(reserve)}% = {_fmt(v + reserve)}%"
                for v in floors.values()
            )
            checks.append(
                (
                    "含储备线推算",
                    "verified",
                    f"按{_MIN}最低线加{_RESERVE}一般储备比例推算，依次为{sums}。",
                    tuple(combined.references.values()),
                )
            )
            notes.append(
                f"按《{BANK}》{_MIN}的最低线，加上{_RESERVE}规定的一般储备（风险加权资产的{_fmt(reserve)}%，由核心一级资本满足）。缺口按含储备线和固定分母计算，各层不能相加。"
            )
        else:
            detail = f"尚未核实与{_MIN}同版、有效且完整的{_RESERVE}，不能推算含储备线。"
            checks.append(("含储备线", "insufficient", detail, ()))
            notes.append(detail)
    else:
        detail = (
            "题设为第三档，请补充适用的附件23全文，不能套用一般门槛。"
            if third
            else f"尚未核实所问日期有效的完整{_MIN}，无法确定最低线或据此推算含储备线。"
        )
        checks.append(("适用门槛", "insufficient", detail, ()))
        notes.append(detail)

    table, trial, below_minimum, below_combined = _trial(values, floors, reserve)
    if minimum:
        detail = f"按《{BANK}》（{minimum.version}）{_MIN}比较未舍入值。题设金额以亿元计。{trial}"
        checks.insert(
            0, ("一般口径最低线比较", "verified", detail, (minimum.references[_MIN],))
        )
    else:
        notes.append(f"题设金额以亿元计。{trial}")
    missing = "、".join(k for k in _CAPITAL if k not in values)
    if missing:
        detail = f"缺少{missing}，请补充后再核对相应指标。"
        checks.append(("未测指标", "insufficient", detail, ()))
        notes.append(detail)
    title = "仅按题设试算，尚不能判断适用门槛。"
    if minimum:
        subject = "已测指标" if missing else "三项"
        title = "若适用一般口径，" + (
            "至少一项低于最低线" if below_minimum else f"{subject}均达到最低线"
        )
        if combined:
            if below_combined:
                title += "，未同时满足最低资本和储备资本要求"
            else:
                title += f"，{subject}也均达到含储备线"
        title += "。"
        scope = (
            f"题设为{tier}，尚需核实该档适用规则"
            if tier
            else "未确认机构档次，请补充所属档次"
        )
        scope += "及储备比例是否经监管调整。尚未核实逆周期、系统重要性银行等额外要求。"
        checks.append(("本行实际适用要求", "insufficient", scope, ()))
        notes.append(scope)
    formula = f"按各级资本净额除以风险加权资产（{_fmt(rwa)}亿元）试算。尚未核对第十九条完整正式公式及净额、分母的计量口径。"
    checks.append(("正式公式与计量口径", "insufficient", formula, ()))
    parts = [f"**{title}**{markers}", table, *notes, formula]
    if reserve is not None and not missing and (card := _card(values, reserve)):
        parts.append(card)
    return "\n\n".join(parts), checks


# Joint capital and leverage analysis. Keep each denominator independent.
_LEVERAGE = "调整后表内外资产余额"
RATIO_ARTICLES = ("第五条", _MIN, _RESERVE, "第三十条")
_FIELD = re.compile(
    r"(?:并表口径)?(核心一级资本净额|一级资本净额|总?资本净额|风险加权资产|调整后表内外资产余额)"
    r"(?:为|是|:|=)?(\d{1,3}(?:,\d{3})*(?:\.\d{1,10})?|\d{1,16}(?:\.\d{1,10})?)(亿元|万元|元)"
)


def ratio_inputs(question: str) -> dict[str, Fraction] | None:
    """Accept a single bank and exact monetary operands in any order."""
    text = unicodedata.normalize("NFKC", question)
    if re.search(r"\d\s+\d", text):
        return None
    text = "".join(text.split())
    head = re.match(
        r"(?:请(?:问|帮我)?(?:计算|测算|试算)?)?(?:某|一家)?(?:一般|非?(?:国内)?系统重要性)?"
        r"(?:商业)?银行(?:\((?:非?(?:国内)?系统重要性(?:商业)?银行|一般银行)\))?[:,]?",
        text,
    )
    if not head or "杠杆率" not in text or "资本" not in text:
        return None
    if re.search(
        r"第二?家|另一家|乙银行|甲银行|如果.*改为|假设.*为|明年|去年|第[一二三]档", text
    ):
        return None
    rest = text[head.end() :]
    values = {}
    # Allow operands in any position, separated by punctuation or conjunctions,
    # while still consuming every unrecognized token in the residual check below.
    residual_parts = []
    pos = 0
    for match in _FIELD.finditer(rest):
        residual_parts.append(rest[pos : match.start()])
        name, amount, unit = match.groups()
        name = name.removeprefix("总")
        if name in values:
            return None
        values[name] = Fraction(amount.replace(",", "")) / _UNITS[unit]
        pos = match.end()
    residual_parts.append(rest[pos:])
    if not {_RWA, _LEVERAGE, "一级资本净额"} <= values.keys():
        return None
    residual = "".join(residual_parts)
    if not re.fullmatch(
        r"(?:请|问|帮我|计算|试算|测算|判断|比较|看|仅|并|及|与|和|的|各|项|指标|分别|是|为|有|多少|哪|存在|不|达标|风险|或|接近|底线|含|"
        r"杠杆率|资本充足率|各级|一级|核心|总|最低|资本|储备|要求|是否|满足|[(),、。;?:]|\d{1,4}(?:\.\d{1,6})?%)+",
        residual,
    ):
        return None
    return values


def joint_ratios(
    question: str, values: dict[str, Fraction], sources: dict[str, dict], as_of: date
) -> tuple[str, list[tuple[str, str]]] | None:
    """Return illustrative calculations only against the reviewed version."""
    basis = verified_basis(BANK, RATIO_ARTICLES, sources, as_of)
    if not basis:
        return None
    refs = basis.references
    floors = _percentages(sources[refs[_MIN]])
    reserve = _percentages(sources[refs[_RESERVE]])
    leverage = _percentages(sources[refs["第三十条"]])
    if len(floors) != 3 or len(reserve) != 1 or len(leverage) != 1:
        return None
    requested = re.findall(r"(\d+(?:\.\d+)?)%", unicodedata.normalize("NFKC", question))
    if requested and (
        len(requested) != 1
        or Fraction(requested[0]) != reserve[0]
        or "储备" not in question
    ):
        return None
    lines = [
        f"按《{BANK}》一般最低要求及储备资本试算，金额统一为亿元，不含其他附加要求。[[{refs['第五条']}]]"
    ]
    amounts = [values[k] for k in _CAPITAL if k in values]
    if amounts != sorted(amounts):
        lines.append(
            "**数据矛盾**：核心一级资本净额应不大于一级资本净额，一级资本净额应不大于总资本净额。以下仅按所给分子分别试算，请先核实报表，不能据此认定实际合规。"
        )

    def display(n: Fraction) -> str:
        with localcontext() as ctx:
            ctx.prec = 80
            rounded = f"{Decimal(n.numerator) / n.denominator:.2f}"
            return _fmt(n, lines=(0,)) if n and not Decimal(rounded) else rounded

    summary = []
    passing = []
    metrics = [("杠杆率", "一级资本净额", _LEVERAGE, leverage[0], Fraction(0))]
    metrics.extend(
        (
            label + "资本充足率" if label != "总资本" else "总资本充足率",
            key,
            _RWA,
            floor,
            reserve[0],
        )
        for (key, label), floor in zip(_CAPITAL.items(), floors, strict=True)
    )
    for label, key, den, floor, extra in metrics:
        if key not in values or not values[den]:
            lines.append(
                f"**{label}**：未提供{key}，无法测算。"
                if key not in values
                else f"**{label}**：{den}为零，无法测算。"
            )
            continue
        rate = values[key] * 100 / values[den]
        target = floor + extra
        delta = rate - target
        shown = display(rate)
        if not shown.startswith("约") and any(
            Fraction(shown) == bound and rate != bound for bound in (floor, target)
        ):
            shown = _fmt(rate, lines=(floor, target))
        summary.append((label, shown + "%"))
        if delta >= 0:
            passing.append((delta, label))
        status = "低于最低线" if rate < floor else "满足最低线"
        if extra:
            status += f"，含储备资本 {_fmt(extra)}% 后要求 {_fmt(target)}%，" + (
                "未达标" if delta < 0 else "达标"
            )
        margin = "缺口" if delta < 0 else "余量"
        if not extra:
            status += "，达标" if delta >= 0 else "，未达标"
        lines.append(
            f"**{label}** = {_fmt(values[key])} ÷ {_fmt(values[den])} ≈ {shown.removeprefix('约')}%。最低 {_fmt(floor)}%，{status}。{margin} {display(abs(delta))} 个百分点（{display(abs(delta) * values[den] / 100)} 亿元）。"
        )
    if passing:
        lines.append(
            f"已达到所比较门槛的指标中，{min(passing)[1]}最接近底线。储备资本由核心一级资本满足，各层缺口不可相加。"
        )
    lines.append(
        f"最低资本及储备要求[[{refs[_MIN]}]][[{refs[_RESERVE]}]]，杠杆率要求[[{refs['第三十条']}]]。比较使用未舍入数值。"
    )
    return "\n\n".join(lines), summary
