"""A unit change must preserve every amount, not merely a displayed ratio."""

import asyncio
import json

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver
from app.schemas.chat import ChatRequest


def _capital(unit="亿元", scale=1):
    return calculate_regulatory_ratio(
        CalculateArguments(
            kind="capital_adequacy",
            unit=unit,
            cet1_capital=5.99 * scale,
            tier1_capital=6.01 * scale,
            total_capital=8.01 * scale,
            risk_weighted_assets=100 * scale,
        )
    )


def _render(raw, *results):
    turn = TurnEvidence()
    for result in results:
        turn.record(result)
    _, answer = asyncio.run(
        deliver(
            f"请核实口径。\n\n```ui:calculator\n{raw}\n```",
            ChatRequest(question="演示测算"),
            ChatContext(),
            turn,
            None,
        )
    )
    if answer.status == "partial":
        assert "```ui:" not in answer.answer
        return None
    assert answer.status == "answered"
    return json.loads(answer.answer.split("```ui:calculator\n")[1].split("\n```")[0])


@pytest.mark.parametrize("unit,scale", [("万元", 10000), ("元", 100000000)])
def test_equivalent_money_renders_the_tool_units_in_both_directions(unit, scale):
    a, b = _capital(), _capital(unit, scale)
    for model, tool in [(a, b), (b, a)]:
        assert _render(json.dumps(model["widget"]), tool) == tool["widget"]


def test_solvency_rating_is_not_money_and_zero_is_not_missing():
    tool = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency",
            core_capital=0,
            actual_capital=3,
            minimum_capital=4,
            risk_rating="C",
        )
    )
    payload = tool["widget"] | {
        "unit": "万元",
        "inputs": {"core": 0, "actual": 30000, "minimum": 40000},
    }
    assert _render(json.dumps(payload), tool) == tool["widget"]
    assert _render(json.dumps(payload | {"risk_rating": "B"}), tool) is None


@pytest.mark.parametrize(
    "change",
    [
        {"unit": "万元"},
        {"unit": "基点"},
        {"unit": []},
        {"unit": "美元"},
        {"buffer_pct": 25000},
        {"inputs": None},
        {"inputs": {}},
        {"inputs": {"cet1": 59900, "tier1": 60100, "total": 80100, "rwa": 1000001}},
    ],
)
def test_no_partial_or_wrong_dimension_conversion(change):
    assert _render(json.dumps(_capital()["widget"] | change), _capital()) is None


def test_no_choice_between_multiple_equivalent_converted_cards():
    a, b, c = _capital(), _capital("万元", 10000), _capital("元", 100000000)
    assert _render(json.dumps(c["widget"]), a, b) is None
    assert _render(json.dumps(b["widget"]), a, b) == b["widget"]


@pytest.mark.parametrize(
    "replacement",
    [
        '"cet1": 1, "cet1": 5.99',
        '"cet1": 5.99000000000000001',
        '"cet1": ' + "7" * 4500,
        '"cet1": 1e999',
        '"cet1": true',
    ],
    ids=["duplicate", "rounded", "oversized", "nonfinite", "boolean"],
)
def test_ambiguous_or_unrepresentable_inputs_never_bind(replacement):
    tool = _capital()
    raw = json.dumps(tool["widget"]).replace('"cet1": 5.99', replacement)
    assert _render(raw, tool) is None
