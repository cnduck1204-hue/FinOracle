import json
from decimal import Decimal
from fractions import Fraction

import pytest

from app.agent.calculation_facts import calculation_facts, matches_calculation
from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.delivery import _QUANTITY


@pytest.mark.parametrize(
    ("core", "actual", "minimum"),
    [
        ("49.999", "99.999", "100"),
        ("0.085", "0.17", "0.17"),
        ("59.999", "119.999", "100"),
        ("60", "120", "100"),
        ("60.001", "120.001", "100"),
        ("11.9998", "23.9998", "20"),
        ("4.1999", "8.3999", "7"),
        ("5404319552844595", "10808639105689191", "9007199254740992"),
        ("2702159776422298", "5404319552844595", "4503599627370496"),
        ("59.999999999999999", "119.999999999999999", "100"),
    ],
)
def test_solvency_thresholds_survive_json_and_fact_binding(core, actual, minimum):
    args = CalculateArguments(
        kind="solvency",
        core_capital=core,
        actual_capital=actual,
        minimum_capital=minimum,
        risk_rating="B",
    )
    receipt = json.loads(json.dumps(calculate_regulatory_ratio(args)))
    facts = tuple(calculation_facts(receipt | {"evidence_ids": ["e1"]}, {"e1": {}}))
    review = False
    for metric, name, raw, floor, line in zip(
        receipt["metrics"],
        ("core", "actual"),
        (core, actual),
        (50, 100),
        (60, 120),
        strict=True,
    ):
        exact = Fraction(Decimal(raw)) * 100 / Fraction(Decimal(minimum))
        assert Decimal(str(receipt["widget"]["inputs"][name])) == Decimal(raw)
        assert Fraction(metric["exact_pct_fraction"]) == exact
        assert metric["meets_minimum"] == (exact >= floor)
        assert (metric["value_pct"] >= floor) == (exact >= floor)
        assert (metric["value_pct"] < line) == (exact < line)
        review |= exact < line
        if exact < line:
            claim = f"实际测算{metric['label']}为{line}%。"
            assert matches_calculation(claim, _QUANTITY.search(claim), facts) is False
        if minimum == "100":
            claim = f"实际测算{metric['label']}为{raw}%。"
            assert matches_calculation(claim, _QUANTITY.search(claim), facts) is True
    assert receipt["key_review"] is review


@pytest.mark.parametrize(("core", "review"), [(59.999, True), (60, None)])
def test_partial_solvency_keeps_inputs_without_a_widget(core, review):
    result = calculate_regulatory_ratio(
        CalculateArguments(kind="solvency", core_capital=core, minimum_capital=100)
    )
    assert result["key_review"] is review
    assert "widget" not in result
    facts = calculation_facts(result | {"evidence_ids": ["e1"]}, {"e1": {}})
    assert {f.metric for f in facts if f.role == "input"} == {"core", "minimum"}


def test_legacy_solvency_facts_tolerate_null_cards_and_recheck_stale_displays():
    result = {"kind": "solvency", "widget": None, "evidence_ids": ["e1"], "metrics": []}
    assert list(calculation_facts(result, {"e1": {}})) == []
    result["widget"] = {"inputs": {"core": 59.999, "minimum": 100}}
    result["metrics"] = [{"key": "core_solvency_ratio", "value_pct": 60}]
    facts = tuple(calculation_facts(result, {"e1": {}}))
    claim = "实际测算核心偿付能力充足率为60%。"
    assert matches_calculation(claim, _QUANTITY.search(claim), facts) is False
