import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio


@pytest.mark.parametrize(
    "days,technical,impaired,floor",
    [
        (3, True, False, "正常类"),
        (3, False, False, "关注类"),
        (7, True, False, "正常类"),
        (8, True, False, "关注类"),
        (90, False, False, "关注类"),
        (91, False, False, "次级类"),
        (7, True, True, "次级类"),
        (270, False, False, "次级类"),
        (271, False, False, "可疑类"),
    ],
)
def test_overdue_floor(days, technical, impaired, floor):
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="overdue_classification",
            overdue_days=days,
            is_technical_overdue=technical,
            credit_impaired=impaired,
        )
    )
    assert result["classification_floor"] == floor
    if floor == "正常类":
        assert "正常类" not in result["summary"]


@pytest.mark.parametrize("year", [2001, 2026, 2031])
def test_calendar_and_fiscal_are_distinct(year):
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=year
        )
    )
    assert result["annual_report_deadline"] == f"{year + 1}-04-30"
    assert result["annual_due_in_calendar_year"] == {
        "report_year": year - 1,
        "deadline": f"{year}-04-30",
    }
    assert result["interim_report_deadline"] == f"{year}-08-31"


def test_tier_unknown_is_not_full_compliance():
    r = calculate_regulatory_ratio(
        CalculateArguments(
            kind="capital_adequacy",
            cet1_capital=60,
            tier1_capital=80,
            total_capital=100,
            risk_weighted_assets=1000,
            unit="亿元",
        )
    )
    assert [m["value_pct"] for m in r["metrics"]] == [6, 8, 10]
    assert "档次" in r["scope"] and "相加" in r["scope"]


def test_calendar_uses_tool_deadline_not_fixed_month():
    from app.agent.calculation_facts import calculation_facts, deadline_warnings

    result = {
        "kind": "deadline",
        "evidence_ids": ["x"],
        "annual_report_deadline": "2033-05-15",
        "annual_due_in_calendar_year": {"report_year": 2031, "deadline": "2032-05-15"},
    }
    facts = tuple(calculation_facts(result, {"x": {}}))
    assert not list(deadline_warnings("2032年内披露的2031年年报最晚2032-05-15", facts))
    assert list(deadline_warnings("2032年内披露的2032年年报最晚2032-05-15", facts))
    assert list(deadline_warnings("2032年度年报最晚2032-05-15", facts))


@pytest.mark.parametrize(
    "values,wrong",
    [("0.5、0.5、0.5", True), ("1.5、0.5、0.5", False), ("1.5、0.5", False)],
)
def test_grouped_gap_not_silently_accepted(values, wrong):
    from app.agent.delivery import CandidateBlock, TurnEvidence, _audit_warnings

    tool = calculate_regulatory_ratio(
        CalculateArguments(
            kind="capital_adequacy",
            cet1_capital=60,
            tier1_capital=80,
            total_capital=100,
            risk_weighted_assets=1000,
            unit="亿元",
        )
    )
    ev = TurnEvidence()
    ev.record(dict(tool, evidence=[{"id": 1, "content": "要求按比例计提。"}]))
    block = CandidateBlock(
        f"缺口分别约{values}个百分点，按核心一级资本口径缺口约15亿元。", ()
    )
    assert ("逐项测算" in str(_audit_warnings(block, ev))) is wrong
    assert [m["gap_amount"] for m in tool["metrics"]] == [15, 5, 5]
    assert [m["gap_pp"] for m in tool["metrics"]] == [1.5, 0.5, 0.5]


def test_diff_does_not_establish_absence_of_prior_obligation():
    from app.agent.delivery import CandidateBlock, TurnEvidence, _audit_warnings

    ev = TurnEvidence()
    ev.record(
        {
            "changes": [],
            "summary": {"added_count": 2},
            "base_version": {},
            "target_version": {},
        }
    )
    notes = _audit_warnings(
        CandidateBlock("试行办法正文无对应章节；修订版新增披露要求。", ()), ev
    )
    assert "条号" in str(notes)
    assert not _audit_warnings(CandidateBlock("条号发生变化。", ()), ev)


@pytest.mark.parametrize(
    "formula,wrong",
    [
        ("3/10 = 1/3", True),
        ("4/12 = 1/3", False),
        ("3/10 ≥ 1/3", True),
        ("3/10 < 1/3", False),
        ("1/0 = 1/3", True),
        ("2028/3/10 = 2031/1/3", False),
    ],
)
def test_fraction_comparison(formula, wrong):
    from app.agent.delivery import CandidateBlock, TurnEvidence, _audit_warnings

    notes = _audit_warnings(CandidateBlock(formula, ()), TurnEvidence())
    assert ("分数" in str(notes)) is wrong
