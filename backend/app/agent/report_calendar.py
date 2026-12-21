"""Project a paired report-year calculation, never a publication-year guess."""

import json
import re
import unicodedata
from datetime import date

from app.agent.calculation_facts import CalculationFact
from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.claim_review import Review
from app.agent.regulatory_evidence import DISCLOSURE, verified_basis

_INTERIM = r"(?:中期报告|半年报|半年度报告)"
_ANNUAL = r"(?:年度报告|年报)"
_JOIN = r"(?:、|和|及|与)"
_PAIR = re.compile(
    r"(?:请问|请计算|请测算)?上市公司(?:的)?([0-9]{4})(?:会计年度|年度)的?"
    rf"(?:{_INTERIM}{_JOIN}{_ANNUAL}|{_ANNUAL}{_JOIN}{_INTERIM})"
    r"(?:分别)?(?:最晚|最迟)?(?:何时披露|什么时候披露|披露(?:期限|截止日|时间)(?:是何时|是什么时候|是哪天)?)"
    r"[?。]?"
)


def calendar_review(
    question: str,
    sources: dict[str, dict],
    as_of: date,
    facts: list[CalculationFact],
    cards: list[tuple[str, dict]],
) -> Review | None:
    """Require the exact periods, original tool outputs AND a current full article.

    Don't backfill missing tool calls, use the year of a publication to infer
    its report period, or let the draft provide regulatory facts or card data.
    """
    if not cards or not any(kind == "ui:deadline" for kind, _ in cards):
        return None
    query = "".join(unicodedata.normalize("NFKC", question).split())
    match = _PAIR.fullmatch(query)
    if not match:
        return None
    year = int(match[1])
    if not 2000 <= year <= 2100:
        return None
    basis = verified_basis(DISCLOSURE, ("第十三条",), sources, as_of)
    subject = f"{year}年度定期报告披露期限"
    if not basis or year <= basis.effective_date.year or year > as_of.year:
        detail = "未核到覆盖该会计年度的完整适用条文，请核对《上市公司信息披露管理办法》第十三条及生效期间。"
        return Review(detail, [(subject, "insufficient", detail, ())])
    alias = basis.references["第十三条"]
    marker = f"[[{alias}]]"
    # Rebuild from the question, not the draft or a different tool invocation.
    expected = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=year
        )
    )
    expiry = sources[alias].get("expiry_date")
    if expiry and str(expiry) <= expected["annual_report_deadline"]:
        detail = "所引版本在年报截止日或之前失效，请核对后续适用版本，暂不列截止日。"
        return Review(detail + marker, [(subject, "insufficient", detail, (alias,))])
    observed = [
        (fact.metric, fact.value)
        for fact in facts
        if fact.kind == "deadline" and fact.role == "result" and fact.basis == alias
    ]
    required = [
        (k, expected[k]) for k in ("interim_report_deadline", "annual_report_deadline")
    ]
    if cards != [("ui:deadline", expected["widget"])] or sorted(observed) != sorted(
        required
    ):
        detail = "本轮测算与所问会计年度或依据未能逐项对应，暂不列截止日。请区分报告所属年度和披露年度。"
        return Review(detail + marker, [(subject, "insufficient", detail, (alias,))])
    lead = (
        f"**{year} 年中报在当年披露，年报在次年披露。**"
        f"按自然年作为会计年度，依据《{DISCLOSURE}》第十三条推算{marker}；不含特殊延期情形。"
    )
    detail = (
        "已按上半年结束后两个月内、会计年度结束后四个月内分别核对编制完成并披露的期限。"
    )
    card = json.dumps(expected["widget"], ensure_ascii=False)
    return Review(
        f"{lead}\n\n```ui:deadline\n{card}\n```",
        [(subject, "verified", detail, (alias,))],
    )
