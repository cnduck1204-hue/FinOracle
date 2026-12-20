"""Exact decisions for fully parsed, single-scenario regulatory questions.

No model draft or model-generated arguments enter this path. A case is not a
publishable decision: bind it to complete, authorized evidence first, and
re-bind at delivery if that snapshot has been refreshed.
"""

import math
import operator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel

from app.agent.calculator import (
    QUALIFYING_RATINGS,
    SOLVENCY_LIMITS,
    CalculateArguments,
    calculate_regulatory_ratio,
)
from app.agent.regulatory_evidence import (
    BANK,
    FUND,
    INSURANCE,
    RISK,
    LegalBasis,
    verified_basis,
)
from app.agent.regulatory_inputs import extract_inputs
from app.schemas.chat import AnswerCheck

Status = Literal["满足", "不满足", "条件不足"]
_OPS = {"≥": operator.ge, ">": operator.gt, "<": operator.lt}


def _fmt(number: Fraction, *, lines: tuple[int, ...] = ()) -> str:
    """Round for reading only, never onto the wrong side of a line."""
    with localcontext() as ctx:
        ctx.prec = 100
        value = Decimal(number.numerator) / number.denominator
        if lines:
            for places in range(4, 60):
                rounded = round(value, places)
                if rounded == value:
                    break
                if rounded not in lines and rounded != 0:
                    return "约" + format(rounded, "f").rstrip("0").rstrip(".")
        return (
            format(value, "f").rstrip("0").rstrip(".") if value % 1 else str(int(value))
        )


def _status(result: bool | None) -> Status:
    return "条件不足" if result is None else "满足" if result else "不满足"


class Comparison(BaseModel, frozen=True):
    label: str
    actual: str
    relation: str
    threshold: str
    status: Status
    # Signed actual - threshold. A positive difference is not necessarily good
    # (e.g. for an upper limit), and reviewed ratios are not pass/fail ratios.
    difference: str | None = None


def _compare(
    label: str,
    actual: Fraction | None,
    op: str,
    line: int,
    unit: str,
    *,
    protect: tuple[int, ...] = (),
) -> Comparison:
    # Protect all lines for one input, not just this row. Example: a ratio
    # below 60% must not read 60% in the row that compares it with 50%.
    return Comparison(
        label=label,
        actual="未提供"
        if actual is None
        else _fmt(actual, lines=(line, *protect) if unit == "%" else ()) + unit,
        relation=op,
        threshold=f"{line}{unit}",
        status=_status(None if actual is None else _OPS[op](actual, line)),
        difference=None
        if actual is None
        else _fmt(actual - line, lines=(0,) if unit == "%" else ())
        + ("个百分点" if unit == "%" else unit),
    )


@dataclass(frozen=True)
class _Finding:
    """One conclusion from the same comparison as the table, before numbering."""

    subject: str
    detail: str
    articles: tuple[str, ...]
    missing: bool = False


class RegulatoryDecision(BaseModel, frozen=True):
    inputs: dict[str, str]
    basis: LegalBasis
    title: str
    metrics: list[tuple[str, str]]
    comparisons: list[Comparison]
    status: Status
    explanation: str
    scope: str
    findings: list[_Finding]

    def checks(self, numbers: dict[str, int]) -> list[AnswerCheck]:
        # Only attach to this rendering of the version-locked, complete basis.
        refs = {
            label: numbers.get(alias) for label, alias in self.basis.references.items()
        }
        if any(type(n) is not int or n < 1 for n in refs.values()) or len(
            set(refs.values())
        ) != len(refs):
            return []
        return [
            AnswerCheck(
                subject=fact.subject,
                state="insufficient" if fact.missing else "verified",
                detail=fact.detail,
                citations=[refs[article] for article in fact.articles],
            )
            for fact in self.findings
        ]

    def markdown(self) -> str:
        rows = (
            ["| 指标 | 实际值 | 判断条件 | 结果 |", "| --- | ---: | ---: | --- |"]
            if self.comparisons
            else []
        )
        rows.extend(
            f"| {row.label} | {row.actual} | {row.relation} {row.threshold} | {row.status} |"
            for row in self.comparisons
        )
        refs = self.basis.references
        markers = "、".join(f"{article}[[{alias}]]" for article, alias in refs.items())
        return "\n\n".join(
            (
                f"**{self.title}**",
                *(["\n".join(rows)] if rows else []),
                self.explanation,
                self.scope,
                f"依据：《{self.basis.document}》（{self.basis.version}）{markers}。",
            )
        )


@dataclass(frozen=True)
class RegulatoryCase:
    document: str
    articles: tuple[str, ...]
    inputs: dict[str, str]

    @property
    def basis(self) -> tuple[tuple[str, str], ...]:
        return tuple((self.document, label) for label in self.articles)

    def bind(
        self, sources: dict[str, dict], as_of: date | None = None
    ) -> RegulatoryDecision | None:
        basis = verified_basis(self.document, self.articles, sources, as_of)
        if not basis:
            return None
        evaluate = {BANK: _bank, INSURANCE: _insurance, FUND: _fund, RISK: _risk}
        return evaluate[self.document](self.inputs, basis)


def parse_case(question: str) -> RegulatoryCase | None:
    parsed = extract_inputs(question)
    if not parsed:
        return None
    document, values = parsed
    if document == BANK:
        labels = ["第六条"]
        if "leverage" in values:
            labels = ["第五条", "第六条", "第三十条"]
        if "tier1_ratio" in values:
            labels.insert(-1, "第二十六条")
        articles = tuple(labels)
    elif document == INSURANCE:
        articles = ("第六条", "第八条", "第二十三条")
    elif document == RISK:
        articles = ("第十条", "第十一条", "第十二条", "第十三条")
    else:
        articles = ("第八十六条", "第八十七条")
    return RegulatoryCase(document, articles, values)


def _tier(
    assets: Fraction, overseas: Fraction | None, rows: list[Comparison]
) -> tuple[str, str]:
    rows.append(_compare("第一档·资产规模", assets, "≥", 5000, "亿元"))
    if assets >= 5000:
        return "第一档", "资产规模已达到第一档标准，无需再满足境外业务条件。"
    if overseas is None:
        note = "不能排除第一档" if assets >= 100 else "不能直接认定第三档"
        return (
            "暂时无法确定所属机构档次",
            f"需补充境外债权债务余额（债权与债务之和），空白不等于零，{note}。",
        )
    rows.extend(
        (
            _compare("第一档·境外余额", overseas, "≥", 300, "亿元"),
            _compare("第一档·境外占比", overseas * 100 / assets, "≥", 10, "%"),
        )
    )
    if overseas >= 300 and overseas * 10 >= assets:
        return "第一档", "境外余额和占比同时达线，符合第一档的另一组条件。"
    rows.append(_compare("第二档·资产规模", assets, "≥", 100, "亿元"))
    if assets < 100:
        rows.append(_compare("小规模银行·境外余额", overseas, ">", 0, "亿元"))
    tier = "第二档" if assets >= 100 or overseas > 0 else "第三档"
    gap = max(Fraction(300), assets / 10) - overseas
    return (
        tier,
        f"未满足第一档条件。固定并表资产余额，境外余额需再增加{_fmt(gap)}亿元才能同时达到金额和占比要求。",
    )


def _bank(values: dict[str, str], basis: LegalBasis) -> RegulatoryDecision:
    rows = []
    metrics = []
    titles = []
    notes = []
    scope = []
    findings = []
    assets = Fraction(values.get("assets", "0"))
    status: Status = "满足"
    if "tier" in values:
        overseas = Fraction(values["overseas"]) if "overseas" in values else None
        tier, note = _tier(assets, overseas, rows)
        metrics.append(("调整后表内外资产", values["assets"] + "亿元"))
        titles.append(
            tier if overseas is None and assets < 5000 else "按通常标准属于" + tier
        )
        if overseas is None and assets < 5000:
            status = "条件不足"
            metrics.append(("需补充", "境外债权债务余额"))
        elif overseas is not None:
            metrics.append(("境外余额", values["overseas"] + "亿元"))
        notes.append(note)
        findings.append(
            _Finding(
                titles[-1],
                f"按并表口径{values['assets']}亿元核对通常标准。{note}",
                ("第六条",),
                status == "条件不足",
            )
        )
        scope.append(
            "以所给资产余额为并表口径为前提，监管部门可根据单家银行情况调整档次。"
        )
    if "leverage" in values:
        ratio = (
            Fraction(values["leverage"])
            if "capital" not in values
            else Fraction(values["capital"]) * 100 / assets
        )
        row = _compare("杠杆率", ratio, "≥", 4, "%")
        rows.append(row)
        metrics.extend((("杠杆率", row.actual), ("最低要求", row.threshold)))
        conditional = "known_tier" not in values
        titles.append(
            ("若适用第三十条，" if conditional else "") + row.status + "最低杠杆率要求"
        )
        if conditional and "tier" not in values:
            if 0 < assets < 100:
                status = "条件不足"
            notes.append("请确认是否为第一、二档银行，不能直接认定适用正文最低线。")
            findings.append(
                _Finding("最低线适用档次", notes[-1], ("第六条",), missing=True)
            )
        if row.status == "不满足" and status != "条件不足":
            status = "不满足"
        if "capital" in values:
            minimum = assets * 4 / 100
            delta = Fraction(values["capital"]) - minimum
            rows.append(
                Comparison(
                    label="一级资本净额",
                    actual=values["capital"] + "亿元",
                    relation="≥",
                    threshold=_fmt(minimum) + "亿元",
                    status=row.status,
                    difference=_fmt(delta) + "亿元",
                )
            )
            kind = "资本缺口" if delta < 0 else "超出最低线" if delta else "差额"
            amount = _fmt(abs(delta)) + "亿元"
            metrics.extend(
                (("最低一级资本净额", _fmt(minimum) + "亿元"), (kind, amount))
            )
            notes.append(
                f"一级资本净额 {values['capital']} 亿元 ÷ 调整后表内外资产余额 {values['assets']} 亿元，杠杆率 {row.actual}。分母固定，最低需{_fmt(minimum)}亿元，{kind}{amount}。"
            )
        method = (
            notes[-1]
            if "capital" in values
            else f"只比较题设列示的杠杆率{row.actual}。"
        )
        findings.append(
            _Finding(
                titles[-1],
                f"{method}仅按第一、二档最低线{row.threshold}比较，判断前不舍入。"
                + (
                    "按题设固定分母试算，未核实第二十条完整正式公式和计量口径。"
                    if "capital" in values
                    else ""
                ),
                ("第三十条", "第五条", "第六条"),
            )
        )
        if "tier1_ratio" in values:
            other = _compare(
                "一级资本充足率", Fraction(values["tier1_ratio"]), "≥", 6, "%"
            )
            rows.append(other)
            titles.append(
                ("若适用第二十六条，" if conditional else "")
                + "一级资本充足率"
                + other.status
                + "最低要求"
            )
            findings.append(
                _Finding(
                    titles[-1],
                    f"以风险加权资产为分母，题设{other.actual}减第一、二档最低线{other.threshold}为{other.difference}。",
                    ("第二十六条", "第五条", "第六条"),
                )
            )
            if other.status == "不满足":
                status = "不满足"
            metrics.extend(
                ((other.label, other.actual), ("最低要求（一级）", other.threshold))
            )
            notes.append(
                f"实际值减最低线：杠杆率 {row.difference}，一级资本充足率 {other.difference}。后者以风险加权资产为分母。"
            )
        scope.append(
            "仅比较第一、二档的最低线，不据此判断整体达标。第三档适用附件23，系统重要性银行另有附加要求。"
        )
    return RegulatoryDecision(
        inputs=values,
        basis=basis,
        title="；".join(titles),
        findings=findings,
        metrics=metrics[:4],
        comparisons=rows,
        status=status,
        explanation="".join(notes),
        scope="".join(scope),
    )


def _insurance(values: dict[str, str], basis: LegalBasis) -> RegulatoryDecision:
    rows = []
    review = []
    notes = []
    for key, name in (("core", "核心"), ("actual", "综合")):
        value = None
        if key in values and "minimum" in values:
            value = Fraction(values[key]) * 100 / Fraction(values["minimum"])
            notes.append(f"{name}：{values[key]} ÷ {values['minimum']}。")
        elif key + "_pct" in values:
            value = Fraction(values[key + "_pct"])
        floor, threshold = SOLVENCY_LIMITS[key]
        rows.append(
            _compare(
                name + "偿付能力充足率", value, "≥", floor, "%", protect=(threshold,)
            )
        )
        review.append(
            _compare(name + "·重点核查", value, "<", threshold, "%", protect=(floor,))
        )
    rating = values.get("rating")
    rows.append(
        Comparison(
            label="风险综合评级",
            actual=rating or "未提供",
            relation="≥",
            threshold="B类",
            status=_status(rating in QUALIFYING_RATINGS if rating else None),
        )
    )
    states = {r.status for r in rows}
    status = (
        "不满足"
        if "不满足" in states
        else "条件不足"
        if "条件不足" in states
        else "满足"
    )
    states = {r.status for r in review}
    review_missing = "满足" not in states and "条件不足" in states
    flagged = (
        "属于重点核查对象"
        if "满足" in states
        else "重点核查条件待核"
        if review_missing
        else "不触发重点核查"
    )
    conclusion = {
        "满足": "偿付能力达标",
        "不满足": "偿付能力不达标",
        "条件不足": "无法确定偿付能力是否达标",
    }[status]
    missing = "、".join(r.label for r in rows if r.status == "条件不足")
    ratios = f"核心{rows[0].actual}、综合{rows[1].actual}"
    method = (
        "按最低资本作分母，比较前不舍入。"
        if "minimum" in values
        else "按题设充足率比较。"
    )
    qualification = (
        f"{method}{ratios}、风险综合评级{rows[2].actual}。"
        f"须同时达到{rows[0].threshold}、{rows[1].threshold}和B类。"
    )
    if status == "条件不足":
        qualification += f"还需补充{missing}。"
    inspection = f"{ratios}。核心低于{review[0].threshold}或综合低于{review[1].threshold}即触发，等于不触发该项。"
    if review_missing:
        inspection += (
            "还需补充"
            + "、".join(r.label for r in rows[:2] if r.status == "条件不足")
            + "。"
        )
    return RegulatoryDecision(
        inputs=values,
        basis=basis,
        title=conclusion + "；" + flagged,
        findings=[
            _Finding(
                conclusion, qualification, ("第八条", "第六条"), status == "条件不足"
            ),
            _Finding(flagged, inspection, ("第二十三条", "第六条"), review_missing),
        ],
        metrics=[
            ("核心充足率", rows[0].actual),
            ("综合充足率", rows[1].actual),
            ("风险综合评级", rows[2].actual),
        ],
        comparisons=rows + review,
        status=status,
        explanation="".join(notes) + "三项要求须同时满足；任一项不满足即不达标。",
        scope="重点核查另行判断：任一充足率严格低于对应核查线即触发，恰好等于不触发该项。",
    )


def _risk(values: dict[str, str], basis: LegalBasis) -> RegulatoryDecision:
    days = int(values["days"]) if "days" in values else None
    loss = Decimal(values["loss"]) if "loss" in values else None
    impairment = values.get("impaired")
    impaired = impairment == "yes"
    # An absent impairment flag is never evidence of a negative finding.
    # Ask the existing calculator for the independent days-only floor if
    # possible; never supply a loss ratio without the required prerequisite.
    receipt = {}
    if days is not None or impaired:
        receipt = calculate_regulatory_ratio(
            CalculateArguments(
                kind="overdue_classification",
                overdue_days=days,
                credit_impaired=impaired,
                expected_loss_pct=loss if impaired else None,
                is_technical_overdue="technical" in values,
            )
        )
    rows = []
    metrics = []
    notes = []
    if days is not None:
        metrics.append(("逾期", f"{days}天"))
        rows.extend(
            _compare("逾期·" + name, Fraction(days), ">", limit, "天")
            for name, limit in (("次级", 90), ("可疑", 270), ("损失", 360))
        )
        notes.append(
            "逾期天数须超过对应界线；逾期至少关注类的规则排除操作性或技术性原因导致的7天内短期逾期。"
        )
    if impaired:
        metrics.append(("信用减值", "已发生"))
        notes.append("已发生信用减值，至少为次级类。")
    if loss is not None or impaired:
        metrics.append(
            ("损失占账面余额", values["loss"] + "%" if loss is not None else "未提供")
        )
        if impaired:
            ratio = Fraction(loss) if loss is not None else None
            rows.extend(
                _compare("已减值·" + name, ratio, "≥", limit, "%", protect=(50, 90))
                for name, limit in (("可疑", 50), ("损失", 90))
            )
        notes.append(
            "减值比例以账面余额为分母，不能改用抵押物估值。50%以上、90%以上均含本数。"
        )
        if not impaired:
            metrics.append(("信用减值", "未发生" if impairment == "no" else "待确认"))
            notes.append(
                f"预期信用损失占账面余额{loss}%。"
                + (
                    "题设明确未发生信用减值，不适用已减值资产的比例规则。"
                    if impairment == "no"
                    else "请确认是否已发生信用减值，不能仅凭损失比例归类。"
                )
            )
        elif loss is None:
            notes.append("需补充预期信用损失占账面余额比例，以核对更严格的下限。")
    floor = receipt.get("classification_floor", "正常类")
    title = (
        "仅凭所给条件无法确定分类"
        if floor == "正常类"
        else "应归为损失类"
        if floor == "损失类"
        else "至少归为" + floor
    )
    if floor in ("次级类", "可疑类") and loss is not None and impaired:
        title += "，所给条件未触发损失类"
    status = (
        "条件不足"
        if floor == "正常类"
        or (
            floor != "损失类"
            and ((loss is not None and not impaired) or (impaired and loss is None))
        )
        else "满足"
    )
    findings = []
    if floor != "正常类":
        # The calculator already selected the strongest trigger. Preserve an
        # established floor even when a stricter floor still needs inputs.
        triggers = [
            rule["condition"]
            for rule in receipt["matched_rules"]
            if rule["floor"] == floor
        ]
        labels = {
            "关注类": "第十条",
            "次级类": "第十一条",
            "可疑类": "第十二条",
            "损失类": "第十三条",
        }
        articles = [labels[floor]]
        detail = "；".join(triggers) + "。"
        if days == 360:
            detail += "按天数归入损失类须超过360天，不含本数。"
            articles.append("第十三条")
        if impaired and loss is not None:
            detail += f"按账面余额占比{loss}%比较，50%和90%均含本数，不先舍入。"
            articles.extend(("第十二条", "第十三条"))
        findings.append(_Finding(title, detail, tuple(dict.fromkeys(articles))))
    if floor != "损失类" and (
        (impaired and loss is None)
        or (loss is not None and impairment not in ("yes", "no"))
    ):
        findings.append(
            _Finding(
                "减值比例适用条件", notes[-1], ("第十二条", "第十三条"), missing=True
            )
        )
    elif floor == "正常类":
        findings.append(
            _Finding(
                title,
                "所给条件不能确定最终分类，请补充逾期、信用减值及其他风险情况。",
                tuple(basis.references),
                missing=True,
            )
        )
    if "recovery" in values:
        findings.append(
            _Finding(
                "实际回收金额",
                "分类条款只规定分类下限，无法据此推算回收金额，还需可回收现金流等资料。",
                ("第十一条", "第十二条", "第十三条"),
                missing=True,
            )
        )
    return RegulatoryDecision(
        inputs=values,
        basis=basis,
        title=title,
        findings=findings,
        metrics=metrics,
        comparisons=rows,
        status=status,
        explanation="".join(notes),
        scope="仅判断题设条件触发的分类下限，不能据此推算实际回收金额，其他分类条件需另核。",
    )


def _fund(values: dict[str, str], basis: LegalBasis) -> RegulatoryDecision:
    total = int(values["total"])
    first = int(values["first"])
    unit = "%" if "attendance_pct" in values else "份"
    opening = _compare(
        "首次参会", Fraction(first), "≥", math.ceil(Fraction(total, 2)), unit
    )
    rows = [opening]
    title = "首次达到开会门槛" if first * 2 >= total else "首次未达到开会门槛"
    notes = ["首次须代表总份额的二分之一以上。"]
    status = opening.status
    attendance = first
    if first * 2 < total:
        notes.append(
            "参会不足时可以、并非必须在原公告开会时间的三个月以后、六个月以内，就原定事项重新召集。"
        )
    findings = [
        _Finding(
            title,
            f"首次参会{opening.actual}，按总份额二分之一计算，至少需{opening.threshold}。",
            ("第八十七条",),
        )
    ]
    if "second" in values:
        attendance = int(values["second"])
        reopened = _compare(
            "重新召集", Fraction(attendance), "≥", math.ceil(Fraction(total, 3)), "份"
        )
        rows.append(reopened)
        status = reopened.status
        reopen = "重开" + ("达到" if status == "满足" else "未达到") + "三分之一的门槛"
        title += "，" + reopen
        findings.append(
            _Finding(
                reopen,
                f"原事项在规定期间重新召集，参会{reopened.actual}，至少需{reopened.threshold}。",
                ("第八十七条",),
            )
        )
    elif status != "满足":
        findings.append(
            _Finding("重新召集是许可，不是义务", notes[-1], ("第八十七条",))
        )
    metrics = [(r.label, r.actual) for r in rows]
    if "votes" in values or "missing_votes" in values:
        if status != "满足":
            notes.append("参会份额不足，不能据赞成票数认定通过。")
        else:
            vote, status = _vote(values, attendance, rows, metrics, notes)
            title += "；" + vote.subject
            findings.append(vote)
    return RegulatoryDecision(
        inputs=values,
        basis=basis,
        title=title,
        findings=findings,
        metrics=metrics,
        comparisons=rows,
        status=status,
        explanation="".join(notes),
        scope="仅核对公募基金大会的份额与表决门槛，按整份整票计算，其他程序条件另核。",
    )


def _vote(
    values: dict[str, str],
    attendance: int,
    rows: list[Comparison],
    metrics: list[tuple[str, str]],
    notes: list[str],
) -> tuple[_Finding, Status]:
    refs = ("第八十七条", "第八十六条")
    special = values.get("matter") == "special"
    ratio = "三分之二" if special else "二分之一"
    if "matter" not in values or "attendance_pct" in values:
        missing = []
        if "matter" not in values:
            missing.append("审议事项（决定按二分之一还是三分之二表决）")
        if "attendance_pct" in values:
            missing.append("参会代表的具体份额")
        if "votes" not in values:
            missing.append("赞成票数")
        note = "仅凭开会门槛不能认定通过。请补充" + "、".join(missing) + "。"
        notes.append(note)
        return _Finding("尚不能判断表决是否通过", note, refs, missing=True), "条件不足"

    limit = math.ceil(
        Fraction(attendance * 2, 3) if special else Fraction(attendance, 2)
    )
    votes = int(values["votes"]) if "votes" in values else None
    row = _compare(
        "赞成票", Fraction(votes) if votes is not None else None, "≥", limit, "票"
    )
    rows.append(row)
    metrics.append(("通过门槛", row.threshold))
    method = f"每份一票，按参会持有人所持{attendance}票的{ratio}以上计算，至少需{row.threshold}赞成。"
    notes.append(method)
    if votes is None:
        notes.append("请补充赞成票数，才能与通过门槛比较。")
        return _Finding(
            "尚不能判断表决是否通过", method + notes[-1], refs, missing=True
        ), row.status

    kind = "缺票" if votes < limit else "超出票数" if votes > limit else "差额"
    metrics.append((kind, f"{abs(limit - votes)}票"))
    subject = "表决通过" if votes >= limit else "表决未通过"
    difference = (
        f"还差{limit - votes}票。"
        if votes < limit
        else f"超过门槛{votes - limit}票。"
        if votes > limit
        else "恰好达到门槛。"
    )
    notes.append(difference)
    if votes >= limit:
        notes.append("大会决定的事项应当依法报国务院证券监督管理机构备案，并予以公告。")
    return _Finding(
        subject, method + f"实际{row.actual}，" + difference, refs
    ), row.status
