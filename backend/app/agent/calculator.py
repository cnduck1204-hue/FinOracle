"""确定性金融监管指标测算工具（calculate_regulatory_ratio）。

避免大模型口算资本充足率、偿付能力充足率等关键比例；返回精确计算结果、达标判定
以及可直接用于前端 `ui:calculator` 交互组件的初始参数。
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.articles import ArticleArguments, get_article
from app.agent.context import ChatContext


class CalculateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "capital_adequacy",
        "solvency",
        "overdue_classification",
        "deadline",
    ] = Field(
        description=(
            "测算类型：capital_adequacy（商业银行资本充足率）、solvency（保险公司偿付能力充足率）、"
            "overdue_classification（贷款逾期天数与多条件风险分类下限判定）、"
            "deadline（法定期限与截止日期推算，如年报/半年报披露截止日或反洗钱10年保存期）"
        )
    )
    # 商业银行资本充足率参数
    cet1_capital: float | None = Field(default=None, ge=0, description="核心一级资本净额")
    tier1_capital: float | None = Field(default=None, ge=0, description="一级资本净额")
    total_capital: float | None = Field(default=None, ge=0, description="资本净额")
    risk_weighted_assets: float | None = Field(default=None, gt=0, description="风险加权资产")
    conservation_buffer_pct: float = Field(
        default=2.5, ge=0, le=10, description="储备资本要求百分比，默认 2.5"
    )
    surcharge_pct: float = Field(
        default=0.0, ge=0, le=10, description="系统重要性银行附加资本要求百分比，默认 0"
    )
    # 保险公司偿付能力参数
    core_capital: float | None = Field(default=None, ge=0, description="保险公司核心资本")
    actual_capital: float | None = Field(default=None, ge=0, description="保险公司实际资本")
    minimum_capital: float | None = Field(default=None, gt=0, description="保险公司最低资本")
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
    expected_loss_pct: float | None = Field(
        default=None, ge=0, le=100, description="已发生信用减值时的预期信用损失占账面余额百分比"
    )
    # 法定期限与截止日期推算参数
    deadline_type: Literal["periodic_report", "aml_retention"] | None = Field(
        default=None,
        description="期限推算子类型：periodic_report（上市公司年报/半年报披露截止日）或 aml_retention（反洗钱10年保存期）",
    )
    fiscal_year: int | None = Field(
        default=None, ge=2000, le=2100, description="会计年度（如 2026）"
    )
    base_date: str | None = Field(
        default=None,
        max_length=16,
        description="起算日期 YYYY-MM-DD（如业务关系结束日 2026-06-15）",
    )
    unit: str = Field(default="亿元", max_length=16, description="金额单位，默认 亿元")


def _calculate_capital_adequacy(args: CalculateArguments) -> dict:
    rwa = args.risk_weighted_assets
    if rwa is None or rwa <= 0:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少大于 0 的风险加权资产"}
    buffer_total = round(args.conservation_buffer_pct + args.surcharge_pct, 4)
    specs = [
        ("cet1_ratio", "核心一级资本充足率", args.cet1_capital, 5.0),
        ("tier1_ratio", "一级资本充足率", args.tier1_capital, 6.0),
        ("total_ratio", "资本充足率", args.total_capital, 8.0),
    ]
    metrics = []
    for key, label, numerator, minimum in specs:
        if numerator is None:
            continue
        ratio = round((numerator / rwa) * 100.0, 2)
        with_buffer = round(minimum + buffer_total, 2)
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
                "value_pct": ratio,
                "minimum_pct": minimum,
                "with_buffer_pct": with_buffer,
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

    widget = {
        "kind": "capital_adequacy",
        "title": "资本充足率测算",
        "unit": args.unit,
        "buffer_pct": buffer_total,
        "inputs": {
            "cet1": args.cet1_capital if args.cet1_capital is not None else 0,
            "tier1": args.tier1_capital if args.tier1_capital is not None else 0,
            "total": args.total_capital if args.total_capital is not None else 0,
            "rwa": rwa,
        },
    }
    return {
        "kind": "capital_adequacy",
        "unit": args.unit,
        "buffer_pct": buffer_total,
        "metrics": metrics,
        "meets_minimum": all_min,
        "meets_with_buffer": all_buf,
        "summary": summary,
        "widget_type": "ui:calculator",
        "widget": widget,
    }


def _calculate_solvency(args: CalculateArguments) -> dict:
    minimum = args.minimum_capital
    if minimum is None or minimum <= 0:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少大于 0 的最低资本"}
    metrics = []
    if args.core_capital is not None:
        core_ratio = round((args.core_capital / minimum) * 100.0, 2)
        metrics.append(
            {
                "key": "core_solvency_ratio",
                "label": "核心偿付能力充足率",
                "value_pct": core_ratio,
                "minimum_pct": 50.0,
                "meets_minimum": core_ratio >= 50.0,
                "status": "达标" if core_ratio >= 50.0 else "低于50%监管底线",
            }
        )
    if args.actual_capital is not None:
        comp_ratio = round((args.actual_capital / minimum) * 100.0, 2)
        metrics.append(
            {
                "key": "comprehensive_solvency_ratio",
                "label": "综合偿付能力充足率",
                "value_pct": comp_ratio,
                "minimum_pct": 100.0,
                "meets_minimum": comp_ratio >= 100.0,
                "status": "达标" if comp_ratio >= 100.0 else "低于100%监管底线",
            }
        )
    if not metrics:
        return {"error": "INVALID_TOOL_ARGUMENTS", "message": "至少需要提供核心资本或实际资本"}

    rating_ok: bool | None = None
    rating_clean = (args.risk_rating or "").strip().upper()
    if rating_clean:
        rating_ok = rating_clean.startswith(("A", "B"))

    ratios_ok = all(m["meets_minimum"] for m in metrics)
    if ratios_ok and rating_ok is True:
        summary = "偿付能力三项指标均达标"
    elif ratios_ok and rating_ok is False:
        summary = f"偿付能力充足率达标，但风险综合评级（{rating_clean}）未达B类及以上，整体不达标"
    elif ratios_ok:
        summary = "已测算的偿付能力充足率达标（还须同时满足风险综合评级B类及以上）"
    else:
        summary = "偿付能力充足率未达监管底线，属于偿付能力不达标"

    widget = {
        "kind": "solvency",
        "title": "偿付能力充足率测算",
        "unit": args.unit,
        "inputs": {
            "core": args.core_capital if args.core_capital is not None else 0,
            "actual": args.actual_capital if args.actual_capital is not None else 0,
            "minimum": minimum,
        },
        "risk_rating": rating_clean or None,
    }
    return {
        "kind": "solvency",
        "unit": args.unit,
        "metrics": metrics,
        "risk_rating": rating_clean or None,
        "risk_rating_meets_minimum": rating_ok,
        "summary": summary,
        "widget_type": "ui:calculator",
        "widget": widget,
    }


_SEVERITY_ORDER = {"正常类": 0, "关注类": 1, "次级类": 2, "可疑类": 3, "损失类": 4}


def _calculate_overdue_classification(args: CalculateArguments) -> dict:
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
                    "floor": "正常类（可不因该项划为关注类）",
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
        else "未触发一般逾期下调底线（正常类）"
    )
    widget = {
        "kind": "overdue_classification",
        "title": "贷款逾期天数与风险分类下限",
        "unit": "天",
        "buffer_pct": 0,
        "inputs": {
            "days": days,
            "technical": 1 if args.is_technical_overdue else 0,
        },
    }
    return {
        "kind": "overdue_classification",
        "overdue_days": days,
        "is_technical_overdue": args.is_technical_overdue,
        "credit_impaired": args.credit_impaired,
        "expected_loss_pct": args.expected_loss_pct,
        "classification_floor": floor,
        "matched_rules": matched_rules,
        "summary": summary,
        "widget_type": "ui:calculator",
        "widget": widget,
    }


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
            "summary": f"{year}年半年报最晚 {interim}，年报最晚 {annual}",
            "widget_type": "ui:deadline",
            "widget": widget,
        }

    if args.deadline_type == "aml_retention":
        if not args.base_date:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "缺少起算日期 base_date（YYYY-MM-DD）"}
        try:
            start = date.fromisoformat(args.base_date)
        except ValueError:
            return {"error": "INVALID_TOOL_ARGUMENTS", "message": "base_date 须为 YYYY-MM-DD 格式"}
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
            "note": "如届满时仍涉及反洗钱调查，须保存至调查结束",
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
        ]
    if args.kind == "overdue_classification":
        return [
            ("商业银行金融资产风险分类办法", "第十条"),
            ("商业银行金融资产风险分类办法", "第十一条"),
            ("商业银行金融资产风险分类办法", "第十二条"),
            ("商业银行金融资产风险分类办法", "第十三条"),
        ]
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
    for doc_title, article in _basis_articles_for(args):
        lookup = await get_article(
            ArticleArguments(document=doc_title, article=article),
            document_ids,
            session,
            context,
        )
        if items := lookup.get("evidence"):
            basis_evidence.extend(items)
    if basis_evidence:
        result["evidence"] = basis_evidence
    return result
