"""确定性金融监管指标测算工具（calculate_regulatory_ratio）。

避免大模型口算资本充足率、偿付能力充足率等关键比例；返回精确计算结果、达标判定
以及可直接用于前端 `ui:calculator` 交互组件的初始参数。
"""

import math
import sys
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import ArticleArguments, get_basis_articles
from app.agent.context import ChatContext
from app.agent.financial_calculators import (
    ALM_DOC,
    COMPANY_LAW,
    calculate_insurance_alm,
    calculate_statutory_reserve,
)


class CalculateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    kind: Literal[
        "capital_adequacy",
        "solvency",
        "overdue_classification",
        "deadline",
        "insurance_alm",
        "statutory_reserve",
    ] = Field(
        description="依次为银行资本充足率、保险偿付能力、逾期及信用减值风险分类下限、法定期限、保险资产负债管理指标、公司法法定公积金提取/转增"
    )
    # 商业银行资本充足率参数
    cet1_capital: float | None = Field(default=None, ge=0, description="核心一级资本净额")
    tier1_capital: float | None = Field(default=None, ge=0, description="一级资本净额")
    total_capital: float | None = Field(default=None, ge=0, description="资本净额")
    risk_weighted_assets: float | None = Field(default=None, gt=0, description="风险加权资产")
    conservation_buffer_pct: float = Field(
        default=2.5, ge=0, le=10, description="储备资本要求百分比"
    )
    surcharge_pct: float = Field(
        default=0.0, ge=0, le=10, description="系统重要性银行附加资本百分比"
    )
    # 保险公司偿付能力参数
    core_capital: Decimal | None = Field(default=None, ge=0, description="保险公司核心资本，高精度金额用十进制字符串")
    actual_capital: Decimal | None = Field(default=None, ge=0, description="保险公司实际资本，高精度金额用十进制字符串")
    minimum_capital: Decimal | None = Field(default=None, gt=0, description="保险公司最低资本，高精度金额用十进制字符串")
    risk_rating: str | None = Field(
        default=None, max_length=8, description="风险综合评级（如 A、B、C、D）"
    )
    # 金融资产风险分类逾期与多条件参数
    overdue_days: int | None = Field(
        default=None, ge=0, le=3650, description="本金、利息或收益逾期天数"
    )
    is_technical_overdue: bool = Field(
        default=False, description="是否属于操作性或技术性原因导致的短期逾期"
    )
    credit_impaired: bool = Field(default=False, description="是否已发生信用减值")
    expected_loss_pct: Decimal | None = Field(
        default=None, ge=0, le=100, description="已减值时预期信用损失占账面余额百分比，高精度用十进制字符串"
    )
    # 法定期限与截止日期推算参数
    deadline_type: Literal["periodic_report", "aml_retention"] | None = Field(
        default=None,
        description="periodic_report 年报/半年报，aml_retention 反洗钱保存期",
    )
    fiscal_year: int | None = Field(
        default=None, ge=2000, le=2100, description="报告所属会计年度；若问披露年度，区分当年应披露的上年度年报"
    )
    base_date: str | None = Field(
        default=None,
        max_length=16,
        description="起算日期 YYYY-MM-DD（如业务关系结束日 2026-06-15）",
    )
    # 保险资产负债管理参数（insurance_alm）
    insurer_type: Literal["property", "life"] | None = Field(
        default=None, description="property 财产保险公司 / life 人身保险公司"
    )
    stable_funds: Decimal | None = Field(default=None, ge=0, description="沉淀资金")
    mid_long_assets: Decimal | None = Field(default=None, gt=0, description="中长期资产")
    insurance_service_revenue: Decimal | None = Field(default=None, description="保险服务收入")
    comprehensive_investment_income: Decimal | None = Field(default=None, description="综合投资收益")
    comprehensive_cost: Decimal | None = Field(default=None, gt=0, description="综合成本")
    inflow_rate_sensitivity: Decimal | None = Field(default=None, description="现金流流入利率敏感度(%)")
    outflow_rate_sensitivity: Decimal | None = Field(default=None, gt=0, description="现金流流出利率敏感度(%)")
    liability_funding_cost: Decimal | None = Field(default=None, gt=0, description="负债资金成本")
    net_investment_income: Decimal | None = Field(default=None, description="净投资收益")
    liability_guaranteed_cost: Decimal | None = Field(default=None, gt=0, description="负债保证成本")
    # 法定公积金参数（statutory_reserve）
    after_tax_profit: Decimal | None = Field(default=None, description="当年税后利润")
    prior_loss: Decimal = Field(default=Decimal(0), ge=0, description="以前年度累计未弥补亏损")
    registered_capital: Decimal | None = Field(default=None, gt=0, description="公司注册资本")
    current_reserve: Decimal | None = Field(default=None, ge=0, description="期初/当前法定公积金余额")
    convert_to_capital: bool = Field(default=False, description="true 为测算转增注册资本最高额")
    unit: str = Field(default="亿元", max_length=16, description="金额单位")

    @field_validator("core_capital", "actual_capital", "minimum_capital", "expected_loss_pct")
    @classmethod
    def _finite_amount(cls, value: Decimal | None) -> Decimal | None:
        if value is None or value.is_zero():
            return None if value is None else Decimal(0)
        if not math.isfinite(float(value)) or not float(value):
            raise ValueError("金额超出测算范围")
        return value


def _json_amount(value: Decimal) -> float | str:
    # Keep legacy numeric cards when the decimal survives a JSON round trip.
    number = float(value)
    return number if Decimal(str(number)) == value else str(value)


def _percentage(amount: float | Decimal, base: float | Decimal) -> Fraction:
    return Fraction(str(amount)) * 100 / Fraction(str(base))


def _display_percentage(value: Fraction, *thresholds: float | Decimal) -> float:
    raw = float(value)
    rounded = round(raw, 2)
    for candidate in (rounded, raw):
        if all((Decimal(str(candidate)) >= t) == (value >= t) for t in thresholds):
            return candidate
    # Even float(value) can round a strict shortfall to the threshold itself.
    return math.nextafter(raw, -math.inf if value < Decimal(str(raw)) else math.inf)


def _calculate_capital_adequacy(args: CalculateArguments) -> dict:
    rwa = args.risk_weighted_assets
    if rwa is None or rwa <= 0:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少大于 0 的风险加权资产"}
    buffer_total = Decimal(str(args.conservation_buffer_pct)) + Decimal(
        str(args.surcharge_pct)
    )
    specs = [
        ("cet1_ratio", "核心一级资本充足率", args.cet1_capital, 5.0),
        ("tier1_ratio", "一级资本充足率", args.tier1_capital, 6.0),
        ("total_ratio", "资本充足率", args.total_capital, 8.0),
    ]
    metrics = []
    for key, label, numerator, minimum in specs:
        if numerator is None:
            continue
        ratio = _percentage(numerator, rwa)
        if ratio > sys.float_info.max:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "比率超出测算范围"}
        with_buffer = Decimal(minimum) + buffer_total
        gap = max(Decimal(0), Decimal(str(rwa)) * with_buffer / 100 - Decimal(str(numerator)))
        meets_min = ratio >= minimum
        meets_buf = ratio >= with_buffer
        status = (
            "达标"
            if meets_buf
            else "满足最低要求，但未达储备/附加资本要求"
            if meets_min
            else "未达最低资本要求"
        )
        metrics.append(
            {
                "key": key,
                "label": label,
                "value_pct": _display_percentage(ratio, minimum, with_buffer),
                "exact_pct_fraction": str(ratio),
                "minimum_pct": minimum,
                "with_buffer_pct": float(with_buffer),
                "gap_pp": float(gap * 100 / Decimal(str(rwa))),
                "gap_amount": float(gap),
                "meets_minimum": meets_min,
                "meets_with_buffer": meets_buf,
                "status": status,
            }
        )
    if not metrics:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "至少需要提供一项资本净额"}

    all_min = all(m["meets_minimum"] for m in metrics)
    all_buf = all(m["meets_with_buffer"] for m in metrics)
    if all_buf:
        summary = "满足基础最低资本要求及储备/附加资本要求"
    elif all_min:
        summary = "满足基础最低资本要求，但储备/附加资本不足"
    else:
        summary = "未满足基础最低资本要求"

    result = {
        "kind": "capital_adequacy",
        "unit": args.unit,
        "scope": "仅按一般口径测算；须另核机构档次、特殊规则及适用附加要求。各层资本相互包含，缺口不可直接相加。",
        "buffer_pct": float(buffer_total),
        "metrics": metrics,
        "meets_minimum": all_min,
        "meets_with_buffer": all_buf,
        "summary": summary,
    }
    result["inputs"] = {
        "rwa": rwa,
        **{key.removesuffix("_ratio"): n for key, _, n, _ in specs if n is not None},
    }
    if len(metrics) == len(specs):
        result["widget_type"] = "ui:calculator"
        result["widget"] = {
            "kind": "capital_adequacy",
            "title": "资本充足率测算",
            "unit": args.unit,
            "buffer_pct": float(buffer_total),
            "inputs": result["inputs"],
        }
    else:
        result["summary"] = f"仅就已测算指标：{summary}"
    return result


SOLVENCY_LIMITS = {"core": (50, 60), "actual": (100, 120)}
QUALIFYING_RATINGS = frozenset({"AAA", "AA", "A", "BBB", "BB", "B"})


def _calculate_solvency(args: CalculateArguments) -> dict:
    minimum = args.minimum_capital
    if minimum is None or minimum <= 0:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少大于 0 的最低资本"}
    metrics = []
    inputs = {"minimum": _json_amount(minimum)}
    # 第八条决定是否达标，第二十三条只决定是否重点核查。
    for name, key, label, amount in (
        ("core", "core_solvency_ratio", "核心偿付能力充足率", args.core_capital),
        ("actual", "comprehensive_solvency_ratio", "综合偿付能力充足率", args.actual_capital),
    ):
        floor, review = SOLVENCY_LIMITS[name]
        if amount is None:
            continue
        inputs[name] = _json_amount(amount)
        ratio = _percentage(amount, minimum)
        if ratio > sys.float_info.max:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "比率超出测算范围"}
        metrics.append(
            {
                "key": key,
                "label": label,
                "value_pct": _display_percentage(ratio, floor, review),
                "exact_pct_fraction": str(ratio),
                "minimum_pct": floor,
                "meets_minimum": ratio >= floor,
                "status": "达标" if ratio >= floor else f"低于{floor}%监管底线",
                "below_key_review_threshold": ratio < review,
            }
        )
    if not metrics:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "至少需要提供核心资本或实际资本"}

    rating_ok: bool | None = None
    rating_clean = (args.risk_rating or "").strip().upper().removesuffix("类").strip()
    if args.risk_rating is not None:
        if rating_clean not in QUALIFYING_RATINGS | {"C", "D"}:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "请提供明确的风险综合评级"}
        rating_ok = rating_clean in QUALIFYING_RATINGS

    ratios_ok = all(m["meets_minimum"] for m in metrics)
    if ratios_ok and rating_ok is True and len(metrics) == 2:
        summary = "偿付能力三项指标均达标"
    elif ratios_ok and rating_ok is False:
        summary = f"已测算的充足率达标，但风险综合评级（{rating_clean}）未达B类及以上，整体不达标"
    elif ratios_ok and len(metrics) < 2:
        summary = "已测算指标达标，缺少另一项充足率，无法判定整体达标"
    elif ratios_ok:
        summary = "已测算的偿付能力充足率达标（还须同时满足风险综合评级B类及以上）"
    else:
        summary = "偿付能力充足率未达监管底线，属于偿付能力不达标"

    key_review = any(m["below_key_review_threshold"] for m in metrics)
    result = {
        "kind": "solvency",
        "key_review": key_review if key_review or len(metrics) == 2 else None,
        "unit": args.unit,
        "inputs": inputs,
        "metrics": metrics,
        "risk_rating": rating_clean or None,
        "risk_rating_meets_minimum": rating_ok,
        "summary": summary,
    }
    if len(metrics) == 2:
        result["widget_type"] = "ui:calculator"
        result["widget"] = {
            "kind": "solvency",
            "title": "偿付能力充足率测算",
            "unit": args.unit,
            "inputs": inputs,
            "risk_rating": rating_clean or None,
        }
    return result


_SEVERITY_ORDER = {"正常类": 0, "关注类": 1, "次级类": 2, "可疑类": 3, "损失类": 4}


def _calculate_overdue_classification(args: CalculateArguments) -> dict:
    if args.overdue_days is None and not args.credit_impaired:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "请提供逾期天数或确认信用减值"}
    days = args.overdue_days if args.overdue_days is not None else 0
    matched_rules: list[dict] = []
    floor = "正常类"

    def raise_floor(target: str, condition: str, rule: str) -> None:
        nonlocal floor
        matched_rules.append({"condition": condition, "rule": rule, "floor": target})
        if _SEVERITY_ORDER[target] > _SEVERITY_ORDER[floor]:
            floor = target

    if days > 360:
        raise_floor("损失类", f"逾期 {days} 天（超过360天）", "第十三条第一项")
    elif days > 270:
        raise_floor("可疑类", f"逾期 {days} 天（超过270天）", "第十二条第一项")
    elif days > 90:
        raise_floor("次级类", f"逾期 {days} 天（超过90天）", "第十一条第一项")
    elif days > 0:
        if args.is_technical_overdue and days <= 7:
            matched_rules.append(
                {
                    "condition": f"操作性或技术性原因逾期 {days} 天（7天内）",
                    "rule": "第十条第一项但书",
                    "floor": "该项不触发关注类下限",
                }
            )
        else:
            raise_floor("关注类", f"逾期 {days} 天（未超过90天）", "第十条第一项")

    if args.credit_impaired:
        raise_floor("次级类", "已发生信用减值", "第十一条第二项")
        if args.expected_loss_pct is not None:
            if args.expected_loss_pct >= 90.0:
                raise_floor(
                    "损失类",
                    f"已发生信用减值且预期信用损失占账面余额 {args.expected_loss_pct}%（≥90%）",
                    "第十三条第三项",
                )
            elif args.expected_loss_pct >= 50.0:
                raise_floor(
                    "可疑类",
                    f"已发生信用减值且预期信用损失占账面余额 {args.expected_loss_pct}%（≥50%）",
                    "第十二条第三项",
                )

    summary = (
        f"仅按当前条件，分类下限为「至少{floor}」"
        if floor != "正常类"
        else "仅凭此项未触发下调，不能据此确定最终分类"
    )
    if args.expected_loss_pct is not None and not args.credit_impaired:
        summary += "；未确认已发生信用减值，不能单凭损失比例套用分类标准"
    result = {
        "kind": "overdue_classification",
        "overdue_days": args.overdue_days,
        "is_technical_overdue": args.is_technical_overdue,
        "credit_impaired": args.credit_impaired,
        "expected_loss_pct": (
            _json_amount(args.expected_loss_pct) if args.expected_loss_pct is not None else None
        ),
        "classification_floor": floor,
        "matched_rules": matched_rules,
        "summary": summary,
    }
    # 交互卡只能模拟逾期天数，无法反映信用减值下限。
    if not args.credit_impaired:
        result["widget_type"] = "ui:calculator"
        result["widget"] = {
            "kind": "overdue_classification",
            "title": "贷款逾期天数与风险分类下限",
            "unit": "天",
            "buffer_pct": 0,
            "inputs": {
                "days": days,
                "technical": 1 if args.is_technical_overdue else 0,
            },
        }
    return result


def _calculate_deadline(args: CalculateArguments) -> dict:
    if args.deadline_type == "periodic_report":
        year = args.fiscal_year
        if year is None:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少会计年度 fiscal_year"}
        interim = f"{year}-08-31"
        annual = f"{year + 1}-04-30"
        widget = {
            "mode": "calendar",
            "title": f"{year}年度上市公司定期报告披露截止日",
            "items": [
                {
                    "month": f"{year}年8月",
                    "day": "31",
                    "title": f"{year}年中期报告",
                    "desc": "上半年结束后2个月内披露（第十三条）",
                },
                {
                    "month": f"{year + 1}年4月",
                    "day": "30",
                    "title": f"{year}年年度报告",
                    "desc": "会计年度结束后4个月内披露（第十三条）",
                },
            ],
        }
        return {
            "kind": "deadline",
            "deadline_type": "periodic_report",
            "fiscal_year": year,
            "interim_report_deadline": interim,
            "annual_report_deadline": annual,
            # Distinguish the report year from the calendar year of publication.
            "annual_due_in_calendar_year": {
                "report_year": year - 1,
                "deadline": date.fromisoformat(annual).replace(year=year).isoformat(),
            },
            "summary": f"{year}年半年报最晚 {interim}，年报最晚 {annual}",
            "widget_type": "ui:deadline",
            "widget": widget,
        }

    if args.deadline_type == "aml_retention":
        if not args.base_date:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少起算日期 base_date（YYYY-MM-DD）"}
        try:
            start = date.fromisoformat(args.base_date)
            if start.isoformat() != args.base_date or start.year > date.max.year - 10:
                raise ValueError
        except ValueError:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "请提供可推算十年的 YYYY-MM-DD 起算日期"}
        try:
            end = start.replace(year=start.year + 10)
        except ValueError:
            # 闰年 2 月 29 日顺延至 2 月 28 日
            end = start.replace(year=start.year + 10, day=28)
        widget = {
            "mode": "span",
            "title": "最低保存 10 年",
            "start_date": start.isoformat(),
            "start_label": "业务关系/交易结束",
            "end_date": end.isoformat(),
            "end_label": "满十年对应日期",
            "note": "仅为日期测算，适用条件另核。",
        }
        return {
            "kind": "deadline",
            "deadline_type": "aml_retention",
            "start_date": start.isoformat(),
            "earliest_end_date": end.isoformat(),
            "retention_years": 10,
            "summary": f"自 {start.isoformat()} 起至少保存 10 年，满期对应日为 {end.isoformat()}",
            "widget_type": "ui:deadline",
            "widget": widget,
        }

    return {"error": "INVALID_TOOL_ARGUMENTS", "message": "请指定 deadline_type（periodic_report 或 aml_retention）"}


def calculate_regulatory_ratio(args: CalculateArguments) -> dict:
    if args.kind == "capital_adequacy":
        return _calculate_capital_adequacy(args)
    if args.kind == "solvency":
        return _calculate_solvency(args)
    if args.kind == "overdue_classification":
        return _calculate_overdue_classification(args)
    if args.kind == "insurance_alm":
        if not args.insurer_type:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "请指定 insurer_type（property 或 life）"}
        res = calculate_insurance_alm(
            insurer_type=args.insurer_type,
            unit=args.unit,
            stable_funds=args.stable_funds,
            mid_long_assets=args.mid_long_assets,
            insurance_service_revenue=args.insurance_service_revenue,
            comprehensive_investment_income=args.comprehensive_investment_income,
            comprehensive_cost=args.comprehensive_cost,
            inflow_rate_sensitivity=args.inflow_rate_sensitivity,
            outflow_rate_sensitivity=args.outflow_rate_sensitivity,
            liability_funding_cost=args.liability_funding_cost,
            net_investment_income=args.net_investment_income,
            liability_guaranteed_cost=args.liability_guaranteed_cost,
        )
        res.pop("lines", None)
        res.pop("card_items", None)
        return res
    if args.kind == "statutory_reserve":
        res = calculate_statutory_reserve(
            after_tax_profit=args.after_tax_profit,
            prior_loss=args.prior_loss,
            registered_capital=args.registered_capital,
            current_reserve=args.current_reserve,
            convert_to_capital=args.convert_to_capital,
            unit=args.unit,
        )
        res.pop("lines", None)
        res.pop("card_items", None)
        return res
    return _calculate_deadline(args)


def _basis_articles_for(args: CalculateArguments) -> list[tuple[str, str]]:
    if args.kind == "capital_adequacy":
        return [
            ("商业银行资本管理办法", "第二十六条"),
            ("商业银行资本管理办法", "第二十七条"),
        ]
    if args.kind == "solvency":
        return [
            ("保险公司偿付能力管理规定", "第六条"),
            ("保险公司偿付能力管理规定", "第八条"),
            ("保险公司偿付能力管理规定", "第二十三条"),
        ]
    if args.kind == "overdue_classification":
        return [
            ("商业银行金融资产风险分类办法", "第十条"),
            ("商业银行金融资产风险分类办法", "第十一条"),
            ("商业银行金融资产风险分类办法", "第十二条"),
            ("商业银行金融资产风险分类办法", "第十三条"),
        ]
    if args.kind == "insurance_alm":
        art = "第二十九条" if args.insurer_type == "property" else "第三十条"
        return [(ALM_DOC, art)]
    if args.kind == "statutory_reserve":
        art = "第二百一十四条" if args.convert_to_capital else "第二百一十条"
        return [(COMPANY_LAW, art)]
    if args.kind == "deadline" and args.deadline_type == "periodic_report":
        return [("上市公司信息披露管理办法", "第十三条")]
    if args.kind == "deadline" and args.deadline_type == "aml_retention":
        return [("中华人民共和国反洗钱法", "第三十四条")]
    return []


async def calculate_regulatory_ratio_with_basis(
    args: CalculateArguments,
    document_ids: list[UUID] | None,
    session: AsyncSession,
    context: ChatContext,
) -> dict:
    """执行确定性测算，并自动附带对应的法定依据条文供模型合法引用。"""
    result = calculate_regulatory_ratio(args)
    if "error" in result:
        return result
    basis_evidence: list[dict] = []
    basis_ids: list[int] = []
    missing_basis: list[str] = []
    basis = _basis_articles_for(args)
    lookups = await get_basis_articles(
        [ArticleArguments(document=d, article=a) for d, a in basis],
        document_ids,
        session,
        context,
    )
    for (doc_title, article), lookup in zip(basis, lookups, strict=True):
        basis_evidence.extend(lookup.get("evidence", []))
        if ids := lookup.get("evidence_ids"):
            basis_ids.extend(ids)
        else:
            missing_basis.append(f"《{doc_title}》{article}")
    if basis_evidence:
        result["evidence"] = basis_evidence
    if len(basis_ids) > len(basis_evidence):
        result["evidence_ids"] = basis_ids
    if missing_basis:
        result["missing_basis"] = missing_basis
    return result
