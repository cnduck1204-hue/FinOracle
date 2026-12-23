"""Generalized deterministic financial calculators backed by verified KB articles.

Covers:
1. Insurance ALM regulatory ratios (财产险第二十九条 / 人身险第三十条).
2. Company Law statutory reserve extraction (第二百一十条) & capital conversion floor (第二百一十四条).
3. Commercial bank standardized-approach credit RWA (第五十五条、第六十五条、第七十条).

All arithmetic uses exact Fractions/Decimals. Missing or contradictory inputs are
reported explicitly and never replaced with fabricated defaults.
"""

import re
import unicodedata
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from app.agent.regulatory_evidence import BANK, verified_basis
from app.schemas.chat import VerifiedSummary

ALM_DOC = "保险公司资产负债管理办法"
_ALM_NUMBER = "国家金融监督管理总局令2026年第4号"
_ALM_EFFECTIVE = "2027-01-01"
_ALM_DIGESTS = {
    "第二十九条": "2e704745e9cf060dff1c5e35760acb0833037ce9ef61b8ee4eed4a3b73370932",
    "第三十条": "0f6ba74976651b64a40a41b21c8b2d8f702b1d4942bc41ecab67cf67b51d55b1",
}
COMPANY_LAW = "中华人民共和国公司法"
_UNIT_SCALES = {
    "元": Fraction(1),
    "万元": Fraction(10_000),
    "亿元": Fraction(100_000_000),
}
_MONEY_NUM = r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,10})?|\d{1,16}(?:\.\d{1,10})?)"
_MONEY_UNIT = r"(亿元|万元|元)"
_PCT_NUM = r"(\d{1,6}(?:\.\d{1,8})?)%"


def _clean_text(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _to_fraction(raw: str) -> Fraction:
    return Fraction(raw.replace(",", ""))


def _fmt_decimal(
    value: Fraction, *, places: int = 2, protect: tuple[Fraction, ...] = ()
) -> str:
    """Format exact Fraction cleanly without rounding across a comparison boundary."""
    with localcontext() as ctx:
        ctx.prec = 80
        dec = Decimal(value.numerator) / value.denominator
        rounded = round(dec, places)
        if any(
            (Fraction(str(rounded)) >= bound) != (value >= bound)
            or (Fraction(str(rounded)) == bound and value != bound)
            for bound in protect
        ):
            for extra in range(places + 1, 12):
                cand = round(dec, extra)
                if all(
                    (Fraction(str(cand)) >= bound) == (value >= bound)
                    and not (Fraction(str(cand)) == bound and value != bound)
                    for bound in protect
                ):
                    return format(cand, "f").rstrip("0").rstrip(".")
        text = f"{dec:.{places}f}"
        if places > 0 and "." in text and value == Fraction(text):
            return text
        if text == f"{0:.{places}f}" and value != 0:
            return format(dec, f".{max(places + 2, 4)}f").rstrip("0").rstrip(".")
        return text


def _money_in_unit(value_yuan: Fraction, unit: str) -> str:
    return _fmt_decimal(value_yuan / _UNIT_SCALES[unit], places=2)


def _choose_display_unit(units: set[str]) -> str:
    for preferred in ("亿元", "万元", "元"):
        if preferred in units:
            return preferred
    return "亿元"


def _extract_single_pct(text: str, labels: tuple[str, ...]) -> Fraction | None:
    pattern = (
        r"(?:"
        + "|".join(re.escape(lbl) for lbl in labels)
        + rf")(?:为|是|达|:|=)?{_PCT_NUM}"
    )
    matches = re.findall(pattern, text)
    if len(matches) != 1:
        return None
    return _to_fraction(matches[0])


def _extract_money_strict(
    text: str, labels: tuple[str, ...]
) -> tuple[tuple[Fraction, str] | None, bool]:
    """Return (value, conflicted). Conflicted=True if multiple conflicting occurrences appear."""
    pattern = (
        r"(?:"
        + "|".join(re.escape(lbl) for lbl in labels)
        + rf")(?:累计)?(?:余额|总额|金额)?(?:为|是|达|:|=)?{_MONEY_NUM}{_MONEY_UNIT}"
    )
    matches = re.findall(pattern, text)
    if not matches:
        return None, False
    values = {(_to_fraction(num) * _UNIT_SCALES[unit], unit) for num, unit in matches}
    if len({v[0] for v in values}) > 1:
        return None, True
    return next(iter(values)), False


# ---------------------------------------------------------------------------
# 1. Insurance Asset-Liability Management Ratios (财产险 §29 / 人身险 §30)
# ---------------------------------------------------------------------------


def _calc_ratio_metric(
    label: str,
    numerator: Fraction | None,
    denominator: Fraction | None,
    *,
    floor: Fraction,
    ceiling: Fraction | None = None,
    unit: str,
    formula_desc: str,
) -> tuple[dict, str, tuple[str, str] | None]:
    if numerator is None or denominator is None:
        missing = "分子" if numerator is None else "分母"
        return (
            {
                "label": label,
                "value_pct": None,
                "meets_minimum": None,
                "status": f"缺少{missing}，无法测算",
            },
            f"**{label}**：缺少{missing}数据（{formula_desc}），无法测算。",
            None,
        )
    if denominator <= 0:
        return (
            {
                "label": label,
                "value_pct": None,
                "meets_minimum": None,
                "status": "分母须大于0，无法测算",
            },
            f"**{label}**：分母为 {_money_in_unit(denominator, unit)} {unit}（须大于 0），无法测算。",
            None,
        )
    rate = numerator * 100 / denominator
    bounds = (floor, ceiling) if ceiling is not None else (floor,)
    shown = _fmt_decimal(rate, places=2, protect=bounds)
    if ceiling is not None:
        ok = floor <= rate <= ceiling
        band = f"最低监管标准为 {_fmt_decimal(floor, places=0)}% 至 {_fmt_decimal(ceiling, places=0)}%"
    else:
        ok = rate >= floor
        band = f"最低监管标准为不低于 {_fmt_decimal(floor, places=0)}%"
    diff = rate - floor
    gap_text = ""
    if ceiling is None:
        gap_amount = abs(numerator - denominator * floor / 100)
        gap_text = (
            f"{'余量' if ok else '缺口'} {_fmt_decimal(abs(diff), places=2)} 个百分点"
            f"（约 {_money_in_unit(gap_amount, unit)} {unit}）"
        )
    elif rate < floor:
        gap_text = f"低于下限 {_fmt_decimal(floor - rate, places=2)} 个百分点"
    elif rate > ceiling:
        gap_text = f"高于上限 {_fmt_decimal(rate - ceiling, places=2)} 个百分点"
    else:
        gap_text = "处于监管区间内"
    status = "达标" if ok else "未达标"
    entry = {
        "label": label,
        "value_pct": float(Fraction(shown)),
        "exact_pct_fraction": str(rate),
        "minimum_pct": float(floor),
        **({"maximum_pct": float(ceiling)} if ceiling is not None else {}),
        "meets_minimum": ok,
        "status": status,
    }
    line = (
        f"**{label}** = {formula_desc} = {_fmt_decimal(numerator / _UNIT_SCALES[unit], places=2)}"
        f" ÷ {_fmt_decimal(denominator / _UNIT_SCALES[unit], places=2)} ≈ **{shown}%**。"
        f"{band}，**{status}**（{gap_text}）。"
    )
    return entry, line, (label, f"{shown}%")


def calculate_insurance_alm(
    *,
    insurer_type: str,
    unit: str = "亿元",
    # Property insurance (§29)
    stable_funds: Decimal | None = None,
    mid_long_assets: Decimal | None = None,
    insurance_service_revenue: Decimal | None = None,
    comprehensive_investment_income: Decimal | None = None,
    comprehensive_cost: Decimal | None = None,
    # Life insurance (§30)
    inflow_rate_sensitivity: Decimal | None = None,
    outflow_rate_sensitivity: Decimal | None = None,
    liability_funding_cost: Decimal | None = None,
    net_investment_income: Decimal | None = None,
    liability_guaranteed_cost: Decimal | None = None,
) -> dict:
    """Exact calculation for property (§29) or life (§30) insurer ALM regulatory ratios."""
    scale = _UNIT_SCALES.get(unit)
    if scale is None:
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "金额单位须为元、万元或亿元",
        }

    def to_yuan(val: Decimal | None) -> Fraction | None:
        return Fraction(str(val)) * scale if val is not None else None

    if insurer_type == "property":
        sf = to_yuan(stable_funds)
        mla = to_yuan(mid_long_assets)
        isr = to_yuan(insurance_service_revenue)
        cii = to_yuan(comprehensive_investment_income)
        cc = to_yuan(comprehensive_cost)
        if any(x is not None and x < 0 for x in (sf, mla, cc)):
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "沉淀资金、中长期资产、综合成本不得为负数",
            }
        metrics = []
        lines = []
        cards = []
        if sf is not None or mla is not None:
            metric, text_line, card = _calc_ratio_metric(
                "沉淀资金覆盖率",
                sf,
                mla,
                floor=Fraction(100),
                unit=unit,
                formula_desc="沉淀资金 ÷ 中长期资产",
            )
            metrics.append(metric)
            lines.append(text_line)
            if card:
                cards.append(card)
        if isr is not None or cii is not None or cc is not None:
            num = (isr + cii) if (isr is not None and cii is not None) else None
            metric, text_line, card = _calc_ratio_metric(
                "收入覆盖率",
                num,
                cc,
                floor=Fraction(100),
                unit=unit,
                formula_desc="(保险服务收入 + 综合投资收益) ÷ 综合成本",
            )
            metrics.append(metric)
            lines.append(text_line)
            if card:
                cards.append(card)
        if not metrics:
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "至少需要提供一组财产险资产负债监管指标参数",
            }
        article = "第二十九条"
    elif insurer_type == "life":
        metrics = []
        lines = []
        cards = []
        if inflow_rate_sensitivity is not None or outflow_rate_sensitivity is not None:
            inf = (
                Fraction(str(inflow_rate_sensitivity))
                if inflow_rate_sensitivity is not None
                else None
            )
            outf = (
                Fraction(str(outflow_rate_sensitivity))
                if outflow_rate_sensitivity is not None
                else None
            )
            if inf is None or outf is None or outf <= 0:
                lines.append(
                    "**利率风险对冲率**：缺少有效的流入/流出利率敏感度（分母须大于0），无法测算。"
                )
                metrics.append(
                    {
                        "label": "利率风险对冲率",
                        "value_pct": None,
                        "meets_minimum": None,
                        "status": "数据不足",
                    }
                )
            else:
                rate = inf * 100 / outf
                shown = _fmt_decimal(
                    rate, places=2, protect=(Fraction(50), Fraction(150))
                )
                ok = Fraction(50) <= rate <= Fraction(150)
                extra_note = ""
                if rate < Fraction(50):
                    inf_ok = inf >= Fraction(5)
                    extra_note = (
                        f"（低于50%时另须满足现金流流入利率敏感度不低于5%；当前为 {_fmt_decimal(inf, places=2)}%，"
                        f"{'满足该附加要求' if inf_ok else '亦未满足该附加要求'}。）"
                    )
                metrics.append(
                    {
                        "label": "利率风险对冲率",
                        "value_pct": float(Fraction(shown)),
                        "exact_pct_fraction": str(rate),
                        "minimum_pct": 50.0,
                        "maximum_pct": 150.0,
                        "meets_minimum": ok,
                        "status": "达标" if ok else "未达标",
                    }
                )
                lines.append(
                    f"**利率风险对冲率** = 现金流流入利率敏感度 ÷ 现金流流出利率敏感度 = "
                    f"{_fmt_decimal(inf, places=2)}% ÷ {_fmt_decimal(outf, places=2)}% ≈ **{shown}%**。"
                    f"监管区间 50%–150%，**{'达标' if ok else '未达标'}**。{extra_note}"
                )
                cards.append(("利率风险对冲率", f"{shown}%"))
        if (
            comprehensive_investment_income is not None
            or liability_funding_cost is not None
        ):
            metric, text_line, card = _calc_ratio_metric(
                "综合投资收益覆盖率",
                to_yuan(comprehensive_investment_income),
                to_yuan(liability_funding_cost),
                floor=Fraction(100),
                unit=unit,
                formula_desc="综合投资收益 ÷ 负债资金成本",
            )
            metrics.append(metric)
            lines.append(text_line)
            if card:
                cards.append(card)
        if net_investment_income is not None or liability_guaranteed_cost is not None:
            metric, text_line, card = _calc_ratio_metric(
                "净投资收益覆盖率",
                to_yuan(net_investment_income),
                to_yuan(liability_guaranteed_cost),
                floor=Fraction(100),
                unit=unit,
                formula_desc="净投资收益 ÷ 负债保证成本",
            )
            metrics.append(metric)
            lines.append(text_line)
            if card:
                cards.append(card)
        if not metrics:
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "至少需要提供一组人身险资产负债监管指标参数",
            }
        article = "第三十条"
    else:
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "insurer_type 须为 property 或 life",
        }

    computed = [m for m in metrics if m["meets_minimum"] is not None]
    if computed and all(m["meets_minimum"] for m in computed):
        summary = "所测资产负债监管指标均达标" + (
            "（尚有缺失项待补）" if len(computed) < len(metrics) else ""
        )
    elif any(m["meets_minimum"] is False for m in computed):
        summary = "存在未达标的资产负债监管指标"
    else:
        summary = "缺少必要数据，无法判定达标情况"
    return {
        "kind": "insurance_alm",
        "insurer_type": insurer_type,
        "article": article,
        "unit": unit,
        "metrics": metrics,
        "summary": summary,
        "lines": lines,
        "card_items": cards,
    }


def parse_alm_question(question: str) -> dict | None:
    """Parse explicit single-insurer ALM trial questions (property or life)."""
    text = _clean_text(question)
    if len(text) > 500 or re.search(r"\d\s+\d", question):
        return None
    if re.search(
        r"旧版|历史|修订前|对比|比较|处罚|法律责任|顺便|另外|除此之外|如果.{0,8}改为|两家|另一家",
        text,
    ):
        return None
    if not (
        "资产负债" in text
        or "沉淀资金覆盖率" in text
        or "收入覆盖率" in text
        or "利率风险对冲率" in text
    ):
        return None
    is_prop = (
        "财产保险" in text
        or "财险" in text
        or "沉淀资金" in text
        or "中长期资产" in text
    )
    is_life = (
        "人身保险" in text
        or "寿险" in text
        or "利率风险对冲率" in text
        or "负债保证成本" in text
    )
    if is_prop == is_life:
        return None
    if "流动性覆盖率" in text and re.search(r"流动性覆盖率(?:为|是|=)?\d", text):
        return None
    units: set[str] = set()
    params: dict = {"insurer_type": "property" if is_prop else "life"}

    def grab(field: str, labels: tuple[str, ...]) -> bool:
        val, conflict = _extract_money_strict(text, labels)
        if conflict:
            return False
        if val is not None:
            yuan, unit = val
            units.add(unit)
            params[field] = yuan
        return True

    if is_prop:
        for field, labels in (
            ("stable_funds", ("沉淀资金",)),
            ("mid_long_assets", ("中长期资产",)),
            ("insurance_service_revenue", ("保险服务收入",)),
            ("comprehensive_investment_income", ("综合投资收益",)),
            ("comprehensive_cost", ("综合成本",)),
        ):
            if not grab(field, labels):
                return None
        if not any(
            k in params
            for k in (
                "stable_funds",
                "mid_long_assets",
                "insurance_service_revenue",
                "comprehensive_investment_income",
                "comprehensive_cost",
            )
        ):
            return None
    else:
        inf = _extract_single_pct(text, ("现金流流入利率敏感度", "流入利率敏感度"))
        outf = _extract_single_pct(text, ("现金流流出利率敏感度", "流出利率敏感度"))
        if inf is not None:
            params["inflow_rate_sensitivity"] = inf
        if outf is not None:
            params["outflow_rate_sensitivity"] = outf
        for field, labels in (
            ("comprehensive_investment_income", ("综合投资收益",)),
            ("liability_funding_cost", ("负债资金成本",)),
            ("net_investment_income", ("净投资收益",)),
            ("liability_guaranteed_cost", ("负债保证成本",)),
        ):
            if not grab(field, labels):
                return None
        if len(params) == 1:
            return None

    display_unit = _choose_display_unit(units)
    scale = _UNIT_SCALES[display_unit]
    converted: dict = {"insurer_type": params["insurer_type"], "unit": display_unit}
    for k, v in params.items():
        if k == "insurer_type":
            continue
        if k in ("inflow_rate_sensitivity", "outflow_rate_sensitivity"):
            converted[k] = Decimal(v.numerator) / v.denominator
        else:
            q = v / scale
            with localcontext() as ctx:
                ctx.prec = 50
                converted[k] = Decimal(q.numerator) / q.denominator
    return converted


def render_alm_review(
    params: dict, sources: dict[str, dict], as_of: date
) -> (
    tuple[str, list[tuple[str, str, str, tuple[str, ...]]], VerifiedSummary | None]
    | None
):
    """Render verified ALM calculation against KB text with explicit effective-date guard."""
    article = "第二十九条" if params["insurer_type"] == "property" else "第三十条"
    # Note: ALM regulation has effective_date 2027-01-01 (> 2026-12-23), so verified_basis
    # would reject it as not-yet-effective unless we verify its exact edition & digest here.
    import hashlib

    matches = [
        (alias, src)
        for alias, src in sources.items()
        if src.get("document") == ALM_DOC
        and src.get("article") == article
        and src.get("document_number") == _ALM_NUMBER
        and str(src.get("effective_date")) == _ALM_EFFECTIVE
        and src.get("content")
        and src.get("validity_status") != "repealed"
        and not src.get("date_status_conflict")
        and not src.get("truncated")
        and hashlib.sha256(_clean_text(src["content"]).encode()).hexdigest()
        == _ALM_DIGESTS.get(article)
    ]
    if len(matches) != 1:
        return None
    alias, src = matches[0]
    res = calculate_insurance_alm(**params)
    if res.get("error"):
        return None
    eff_raw = src.get("effective_date")
    eff_date = date.fromisoformat(str(eff_raw)) if eff_raw else None
    is_future = eff_date is not None and eff_date > as_of
    intro = f"**{res['summary']}**"
    if is_future:
        intro += f"（**假设试算**：《{ALM_DOC}》{article}自 **{eff_date.isoformat()}** 起施行，截至 **{as_of.isoformat()}** 尚未生效，库内时效状态待核验，不作为现行合规结论）。[[{alias}]]"
    else:
        intro += f"（按《{ALM_DOC}》{article}试算）。[[{alias}]]"
    kind_name = (
        "财产保险公司" if params["insurer_type"] == "property" else "人身保险公司"
    )
    body = [
        intro,
        *res["lines"],
        f"说明：上述为{kind_name}按题设金额（统一折算为{params['unit']}）的确定性复算。流动性覆盖率最低监管标准为不低于100%，其计算方法须按流动性风险监管规则另行执行。[[{alias}]]",
    ]
    summary = (
        VerifiedSummary(
            kind="decision",
            title=f"{kind_name}ALM指标试算",
            metrics=res["card_items"][:4],
        )
        if res["card_items"]
        else None
    )
    check_detail = (
        f"已按《{ALM_DOC}》{article}公式复算；该办法于 {eff_date.isoformat()} 施行，当前仅为假设试算。"
        if is_future
        else f"已按《{ALM_DOC}》{article}公式复算，未核实报表真实性。"
    )
    checks = [("ALM指标算式及门槛", "verified", check_detail, (alias,))]
    return "\n\n".join(body), checks, summary


# ---------------------------------------------------------------------------
# 2. Company Law Statutory Reserve (第二百一十条提取 / 第二百一十四条转增)
# ---------------------------------------------------------------------------


def calculate_statutory_reserve(
    *,
    after_tax_profit: Decimal | None = None,
    prior_loss: Decimal = Decimal(0),
    registered_capital: Decimal | None = None,
    current_reserve: Decimal | None = None,
    convert_to_capital: bool = False,
    unit: str = "万元",
) -> dict:
    """Exact Company Law §210 extraction or §214 capital-conversion calculation."""
    scale = _UNIT_SCALES.get(unit)
    if scale is None:
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "金额单位须为元、万元或亿元",
        }

    if convert_to_capital:
        if (
            registered_capital is None
            or registered_capital <= 0
            or current_reserve is None
            or current_reserve < 0
        ):
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "转增测算需提供大于0的注册资本与非负法定公积金余额",
            }
        cap_f = Fraction(str(registered_capital)) * scale
        res_f = Fraction(str(current_reserve)) * scale
        retain_min = cap_f * Fraction(25, 100)
        max_convert = max(Fraction(0), res_f - retain_min)
        summary = (
            f"转增后留存法定公积金不得少于转增前注册资本的25%（{_money_in_unit(retain_min, unit)}{unit}），"
            f"最多可转增 {_money_in_unit(max_convert, unit)}{unit}"
        )
        return {
            "kind": "statutory_reserve",
            "mode": "convert",
            "unit": unit,
            "retain_minimum": float(retain_min / scale),
            "max_convertible": float(max_convert / scale),
            "summary": summary,
            "lines": [
                f"- 转增前注册资本：{_money_in_unit(cap_f, unit)} {unit}",
                f"- 当前法定公积金：{_money_in_unit(res_f, unit)} {unit}",
                f"- 法定留存下限（25%）：{_money_in_unit(cap_f / scale, '元' if unit == '元' else unit)} × 25% = **{_money_in_unit(retain_min, unit)} {unit}**",
                f"- 最多可转增金额：max(0, {_money_in_unit(res_f, unit)} − {_money_in_unit(retain_min, unit)}) = **{_money_in_unit(max_convert, unit)} {unit}**",
            ],
            "card_items": [
                ("法定留存下限(25%)", f"{_money_in_unit(retain_min, unit)}{unit}"),
                ("最多可转增", f"{_money_in_unit(max_convert, unit)}{unit}"),
            ],
        }

    if (
        after_tax_profit is None
        or registered_capital is None
        or current_reserve is None
    ):
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "缺少税后利润、注册资本或期初法定公积金余额",
        }
    if registered_capital <= 0 or current_reserve < 0 or prior_loss < 0:
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "注册资本须大于0，未弥补亏损与期初法定公积金不得为负数",
        }

    profit_f = Fraction(str(after_tax_profit)) * scale
    loss_f = Fraction(str(prior_loss)) * scale
    reg_f = Fraction(str(registered_capital)) * scale
    bal_f = Fraction(str(current_reserve)) * scale

    distributable_base = max(Fraction(0), profit_f - loss_f)
    ten_pct = distributable_base * Fraction(1, 10)
    cap_50 = reg_f * Fraction(1, 2)
    gap_to_cap = max(Fraction(0), cap_50 - bal_f)
    mandatory_min = min(ten_pct, gap_to_cap)
    after_full = bal_f + ten_pct
    after_min = bal_f + mandatory_min

    # Check factual comparison between current balance and prior loss
    if loss_f > 0:
        cover_note = (
            f"期初法定公积金 {_money_in_unit(bal_f, unit)} {unit} "
            f"{'足以' if bal_f >= loss_f else '不足以'}弥补以前年度亏损 {_money_in_unit(loss_f, unit)} {unit}；"
            f"但按第二百一十条第二款顺序，提取当年法定公积金前先用当年税后利润补亏，"
            f"提取基数为 {_money_in_unit(profit_f, unit)} − {_money_in_unit(loss_f, unit)} = **{_money_in_unit(distributable_base, unit)} {unit}**。"
        )
    else:
        cover_note = f"无以前年度未弥补亏损，提取基数为 **{_money_in_unit(distributable_base, unit)} {unit}**。"

    if distributable_base == 0:
        conclusion = f"补亏后当年无剩余利润，应提取法定公积金 **0.00 {unit}**。"
    elif gap_to_cap == 0:
        conclusion = (
            f"期初法定公积金 {_money_in_unit(bal_f, unit)} {unit} 已达到注册资本 50%（{_money_in_unit(cap_50, unit)} {unit}），"
            f"依法**可以不再提取**（强制最低为 **0.00 {unit}**；如自愿按 10% 全额计提则为 {_money_in_unit(ten_pct, unit)} {unit}）。"
        )
    elif ten_pct > gap_to_cap:
        conclusion = (
            f"当年**法定强制最低只需补提 {_money_in_unit(mandatory_min, unit)} {unit}**"
            f"（补至注册资本 50% 上限 {_money_in_unit(cap_50, unit)} {unit} 后依法“可以不再提取”）。"
            f"实务中亦存在按当年补亏后利润 10% 全额提取 **{_money_in_unit(ten_pct, unit)} {unit}** 的做法"
            f"（提取后累计 {_money_in_unit(after_full, unit)} {unit}，超出上限的 {_money_in_unit(after_full - cap_50, unit)} {unit} 属自愿提取）。"
        )
    else:
        conclusion = (
            f"当年应提取法定公积金 **{_money_in_unit(ten_pct, unit)} {unit}**"
            f"（提取后累计 {_money_in_unit(after_min, unit)} {unit}，未超过注册资本 50% 上限 {_money_in_unit(cap_50, unit)} {unit}）。"
        )

    return {
        "kind": "statutory_reserve",
        "mode": "extract",
        "unit": unit,
        "distributable_base": float(distributable_base / scale),
        "ten_pct_amount": float(ten_pct / scale),
        "cap_50_pct": float(cap_50 / scale),
        "gap_to_cap": float(gap_to_cap / scale),
        "mandatory_minimum": float(mandatory_min / scale),
        "balance_after_mandatory": float(after_min / scale),
        "balance_after_full": float(after_full / scale),
        "summary": conclusion.replace("**", ""),
        "lines": [
            conclusion,
            f"1. **补亏后基数**：{cover_note}",
            f"2. **按 10% 计算**：{_money_in_unit(distributable_base, unit)} × 10% = **{_money_in_unit(ten_pct, unit)} {unit}**。",
            f"3. **50% 封顶核对**：注册资本 50% = {_money_in_unit(reg_f, unit)} × 50% = **{_money_in_unit(cap_50, unit)} {unit}**。"
            f"期初累计 {_money_in_unit(bal_f, unit)} {unit}{' ≥ ' if bal_f >= cap_50 else ' < '}{_money_in_unit(cap_50, unit)} {unit}，"
            f"距 50% 封顶线尚差 **{_money_in_unit(gap_to_cap, unit)} {unit}**。",
            f"4. **两种口径对照**：① 法定强制最低下限 **{_money_in_unit(mandatory_min, unit)} {unit}**（累计达 {_money_in_unit(after_min, unit)} {unit}）；"
            f"② 全额按 10% 提取 **{_money_in_unit(ten_pct, unit)} {unit}**（累计达 {_money_in_unit(after_full, unit)} {unit}）。",
        ],
        "card_items": [
            ("10%计提额", f"{_money_in_unit(ten_pct, unit)}{unit}"),
            ("50%封顶线", f"{_money_in_unit(cap_50, unit)}{unit}"),
            ("距上限差额", f"{_money_in_unit(gap_to_cap, unit)}{unit}"),
            ("强制最低补提", f"{_money_in_unit(mandatory_min, unit)}{unit}"),
        ],
    }


def parse_statutory_reserve_question(question: str) -> dict | None:
    text = _clean_text(question)
    if len(text) > 400 or "法定公积金" not in text:
        return None
    if re.search(
        r"任意公积金|资本公积金|弥补.{0,4}顺序|旧版|历史|修订前|2018年|对比|比较|处罚|法律责任|程序|顺便|另外|除此之外|如果.{0,8}改为",
        text,
    ):
        return None
    units: set[str] = set()
    convert = "转增" in text or "转为增加注册资本" in text

    profit, c1 = _extract_money_strict(text, ("当年税后利润", "税后利润", "当年利润"))
    loss, c2 = _extract_money_strict(
        text,
        (
            "以前年度累计未弥补亏损",
            "累计未弥补亏损",
            "未弥补亏损",
            "以前年度亏损",
            "亏损",
        ),
    )
    reg, c3 = _extract_money_strict(text, ("公司注册资本", "注册资本"))
    bal, c4 = _extract_money_strict(
        text,
        (
            "此前法定公积金",
            "期初法定公积金",
            "现有法定公积金",
            "当前法定公积金",
            "法定公积金",
        ),
    )
    if any((c1, c2, c3, c4)):
        return None
    if convert:
        if reg is None or bal is None:
            return None
        units.update((reg[1], bal[1]))
        u = _choose_display_unit(units)
        s = _UNIT_SCALES[u]
        return {
            "convert_to_capital": True,
            "unit": u,
            "registered_capital": Decimal((reg[0] / s).numerator)
            / (reg[0] / s).denominator,
            "current_reserve": Decimal((bal[0] / s).numerator)
            / (bal[0] / s).denominator,
        }
    if profit is None or reg is None or bal is None:
        return None
    units.update((profit[1], reg[1], bal[1]))
    if loss is not None:
        units.add(loss[1])
    u = _choose_display_unit(units)
    s = _UNIT_SCALES[u]

    def dec(val: Fraction) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 50
            return Decimal(val.numerator) / val.denominator

    return {
        "unit": u,
        "after_tax_profit": dec(profit[0] / s),
        "prior_loss": dec(loss[0] / s) if loss is not None else Decimal(0),
        "registered_capital": dec(reg[0] / s),
        "current_reserve": dec(bal[0] / s),
    }


def render_statutory_reserve_review(
    params: dict, sources: dict[str, dict], as_of: date
) -> (
    tuple[str, list[tuple[str, str, str, tuple[str, ...]]], VerifiedSummary | None]
    | None
):
    article = "第二百一十四条" if params.get("convert_to_capital") else "第二百一十条"
    basis = verified_basis(COMPANY_LAW, (article,), sources, as_of)
    if not basis:
        return None
    ref = basis.references[article]
    res = calculate_statutory_reserve(**params)
    if res.get("error"):
        return None
    body = [
        f"依据《{COMPANY_LAW}》{article}（金额统一为{params['unit']}）：[[{ref}]]",
        *res["lines"],
    ]
    summary = VerifiedSummary(
        kind="decision",
        title="法定公积金转增测算"
        if res["mode"] == "convert"
        else "法定公积金提取测算",
        metrics=res["card_items"][:4],
    )
    checks = [
        (
            "法定公积金算式及封顶线",
            "verified",
            "已按《公司法》条文精确复算并列明法定下限与全额口径。",
            (ref,),
        )
    ]
    return "\n\n".join(body), checks, summary


# ---------------------------------------------------------------------------
# 3. Commercial Bank Standardized-Approach Credit RWA (§55, §65, §70)
# ---------------------------------------------------------------------------

RWA_ARTICLES = ("第五十五条", "第六十五条", "第七十条")
_INTERBANK_WEIGHTS_T1 = {
    "A+": (Fraction(30), Fraction(20)),
    "A": (Fraction(40), Fraction(20)),
    "B": (Fraction(75), Fraction(50)),
    "C": (Fraction(150), Fraction(150)),
}
_INTERBANK_WEIGHTS_T2 = (Fraction(40), Fraction(20))


def calculate_rwa_weight(
    items: list[dict],
    *,
    bank_tier: int = 1,
    unit: str = "亿元",
) -> dict:
    """Calculate exact (book_value - impairment) * risk_weight for interbank & real-estate exposures."""
    scale = _UNIT_SCALES.get(unit)
    if scale is None or not items or bank_tier not in (1, 2):
        return {
            "error": "INVALID_TOOL_ARGUMENTS",
            "message": "参数不完整或银行档次无效",
        }
    rows = []
    total_t1 = Fraction(0)
    total_t2 = Fraction(0)
    has_tier_diff = False
    for item in items:
        kind = item.get("kind")
        book = Fraction(str(item["book_value"])) * scale
        imp = Fraction(str(item.get("impairment", 0))) * scale
        if book < 0 or imp < 0 or imp > book:
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "账面价值与减值准备须非负且减值不得大于账面价值",
            }
        net = book - imp
        if kind == "interbank":
            rating = str(item.get("rating", "")).upper()
            if rating not in _INTERBANK_WEIGHTS_T1:
                return {
                    "error": "INVALID_TOOL_ARGUMENTS",
                    "message": "同业暴露评级须为 A+、A、B 或 C",
                }
            short_term = bool(item.get("short_term", False))
            w_t1 = _INTERBANK_WEIGHTS_T1[rating][1 if short_term else 0]
            w_t2 = _INTERBANK_WEIGHTS_T2[1 if short_term else 0]
            rwa_t1 = net * w_t1 / 100
            rwa_t2 = net * w_t2 / 100
            total_t1 += rwa_t1
            total_t2 += rwa_t2
            has_tier_diff |= rwa_t1 != rwa_t2
            rows.append(
                {
                    "label": item.get("label") or f"{rating}级同业暴露",
                    "net": _money_in_unit(net, unit),
                    "weight_t1": f"{w_t1}%",
                    "weight_t2": f"{w_t2}%",
                    "rwa_t1": _money_in_unit(rwa_t1, unit),
                    "rwa_t2": _money_in_unit(rwa_t2, unit),
                    "basis": "第六十五条",
                    "note": "原始期限三个月（含）以内（或跨境货物贸易六个月含以内）"
                    if short_term
                    else "一般期限",
                }
            )
        elif kind == "real_estate_dev":
            prudent = bool(item.get("prudent", False))
            w = Fraction(100) if prudent else Fraction(150)
            rwa = net * w / 100
            total_t1 += rwa
            total_t2 += rwa
            rows.append(
                {
                    "label": item.get("label") or "房地产开发贷款",
                    "net": _money_in_unit(net, unit),
                    "weight_t1": f"{w}%",
                    "weight_t2": f"{w}%",
                    "rwa_t1": _money_in_unit(rwa, unit),
                    "rwa_t2": _money_in_unit(rwa, unit),
                    "basis": "第七十条",
                    "note": "符合附件2审慎要求" if prudent else "未满足审慎要求",
                }
            )
        else:
            return {
                "error": "INVALID_TOOL_ARGUMENTS",
                "message": "暂不支持该风险暴露类型",
            }
    primary_total = total_t1 if bank_tier == 1 else total_t2
    return {
        "kind": "rwa_weight",
        "unit": unit,
        "bank_tier": bank_tier,
        "rows": rows,
        "total_t1": _money_in_unit(total_t1, unit),
        "total_t2": _money_in_unit(total_t2, unit),
        "has_tier_diff": has_tier_diff,
        "primary_total": _money_in_unit(primary_total, unit),
        "summary": f"权重法下合计信用风险加权资产为 {_money_in_unit(primary_total, unit)} {unit}"
        + (
            f"（第二档口径合计 {_money_in_unit(total_t2, unit)} {unit}）"
            if has_tier_diff and bank_tier == 1
            else ""
        ),
    }


def _parse_months(text: str) -> int | None:
    m = re.search(
        r"原始期限(?:为)?(\d{1,3}|一|二|两|三|四|五|六|七|八|九|十|十二)个?月", text
    )
    if not m:
        return None
    raw = m[1]
    if raw.isdigit():
        return int(raw)
    mapping = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
        "十二": 12,
    }
    return mapping.get(raw)


def parse_rwa_question(question: str) -> dict | None:
    """Parse explicit interbank + real-estate development RWA questions safely."""
    text = _clean_text(question)
    if len(text) > 500 or "风险加权资产" not in text:
        return None
    if not (
        "权重法" in text or ("商业银行资本管理办法" in text and "账面价值" in text)
    ):
        return None
    if re.search(
        r"内部评级法|内评法|表外|信用转换系数|缓释|抵押物|旧版|历史|修订前|对比|比较|顺便|另外|两家|另一家",
        text,
    ):
        return None
    items = []
    units: set[str] = set()
    # Clause 1: interbank exposure
    ib_match = re.search(
        rf"([ABC]\+?)级(?:境内(?:外)?|境外)?(?:商业)?银行[^。；]{{0,40}}?{_MONEY_NUM}{_MONEY_UNIT}",
        text,
    )
    if ib_match:
        rating, raw_book, u_book = ib_match.groups()
        seg = text[ib_match.start() : min(len(text), ib_match.end() + 45)]
        imp_m = re.search(rf"(?:减值准备|拨备)(?:为|是)?{_MONEY_NUM}{_MONEY_UNIT}", seg)
        if not imp_m and re.search(r"减值准备|拨备", seg):
            return None
        book_yuan = _to_fraction(raw_book) * _UNIT_SCALES[u_book]
        imp_yuan = (
            _to_fraction(imp_m[1]) * _UNIT_SCALES[imp_m[2]] if imp_m else Fraction(0)
        )
        units.add(u_book)
        if imp_m:
            units.add(imp_m[2])
        months = _parse_months(seg)
        if months is None:
            return None
        short_term = months <= 3 or ("跨境货物贸易" in seg and months <= 6)
        items.append(
            {
                "kind": "interbank",
                "rating": rating,
                "book_value": book_yuan,
                "impairment": imp_yuan,
                "short_term": short_term,
                "label": f"{rating}级同业暴露（{months}个月）",
            }
        )
    # Clause 2: real-estate development loan
    re_match = re.search(
        rf"房地产开发(?:项目)?[^。；]{{0,40}}?{_MONEY_NUM}{_MONEY_UNIT}",
        text,
    )
    if re_match:
        raw_book, u_book = re_match.groups()
        seg = text[re_match.start() : min(len(text), re_match.end() + 45)]
        if not ("贷款" in seg or "账面价值" in seg):
            return None
        if not ("审慎要求" in seg or "未满足" in seg or "不符合" in seg):
            return None
        imp_m = re.search(rf"(?:减值准备|拨备)(?:为|是)?{_MONEY_NUM}{_MONEY_UNIT}", seg)
        if re.search(r"未计提|无减值", seg):
            imp_yuan = Fraction(0)
        elif imp_m:
            imp_yuan = _to_fraction(imp_m[1]) * _UNIT_SCALES[imp_m[2]]
            units.add(imp_m[2])
        elif re.search(r"减值准备|拨备", seg):
            return None
        else:
            imp_yuan = Fraction(0)
        units.add(u_book)
        prudent = not bool(re.search(r"不符合审慎|未满足审慎|不满足审慎", seg))
        items.append(
            {
                "kind": "real_estate_dev",
                "book_value": _to_fraction(raw_book) * _UNIT_SCALES[u_book],
                "impairment": imp_yuan,
                "prudent": prudent,
                "label": "房地产开发贷款",
            }
        )
    if not items:
        return None
    tier = 2 if "第二档" in text else 1
    u = _choose_display_unit(units)
    s = _UNIT_SCALES[u]
    normalized_items = []
    for it in items:
        with localcontext() as ctx:
            ctx.prec = 50
            b_q = it["book_value"] / s
            i_q = it["impairment"] / s
            normalized_items.append(
                {
                    **it,
                    "book_value": Decimal(b_q.numerator) / b_q.denominator,
                    "impairment": Decimal(i_q.numerator) / i_q.denominator,
                }
            )
    return {"items": normalized_items, "bank_tier": tier, "unit": u}


def render_rwa_review(
    params: dict, sources: dict[str, dict], as_of: date
) -> (
    tuple[str, list[tuple[str, str, str, tuple[str, ...]]], VerifiedSummary | None]
    | None
):
    basis = verified_basis(BANK, RWA_ARTICLES, sources, as_of)
    if not basis:
        return None
    refs = basis.references
    res = calculate_rwa_weight(
        params["items"], bank_tier=params["bank_tier"], unit=params["unit"]
    )
    if res.get("error"):
        return None
    u = res["unit"]
    lines = [
        f"**合计信用风险加权资产（权重法，{'第一档' if res['bank_tier'] == 1 else '第二档'}口径）：{res['primary_total']} {u}**"
        + (
            f"（若属第二档商业银行不划分同业级别，合计为 **{res['total_t2']} {u}**）。"
            if res["has_tier_diff"] and res["bank_tier"] == 1
            else "。"
        )
        + f"表内资产应先扣除相应减值准备再乘以风险权重。[[{refs['第五十五条']}]]"
    ]
    for row in res["rows"]:
        lines.append(
            f"- **{row['label']}**：净额 {row['net']} {u} × {row['weight_t1']} = **{row['rwa_t1']} {u}**"
            + (
                f"（第二档权重 {row['weight_t2']}，对应 **{row['rwa_t2']} {u}**）"
                if row["rwa_t1"] != row["rwa_t2"]
                else ""
            )
            + f"；{row['note']}。[[{refs[row['basis']]}]]"
        )
    if any(r["basis"] == "第六十五条" for r in res["rows"]):
        lines.append(
            f"注：境外商业银行风险暴露一般不低于注册地主权权重底线，但原始期限三个月（含）以内或跨境货物贸易六个月（含）以内不受该底线约束。[[{refs['第六十五条']}]]"
        )
    card_items = [(r["label"], f"{r['rwa_t1']}{u}") for r in res["rows"][:2]]
    card_items.append(("合计RWA(第一档)", f"{res['total_t1']}{u}"))
    if res["has_tier_diff"]:
        card_items.append(("合计RWA(第二档)", f"{res['total_t2']}{u}"))
    summary = VerifiedSummary(
        kind="decision", title="权重法RWA精确测算", metrics=card_items[:4]
    )
    checks = [
        (
            "权重法RWA算式",
            "verified",
            "已按第五十五条扣减减值并精确乘以第六十五/七十条风险权重。",
            tuple(refs.values()),
        )
    ]
    return "\n\n".join(lines), checks, summary
