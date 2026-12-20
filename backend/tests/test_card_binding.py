import asyncio
import json

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver
from app.schemas.chat import ChatRequest


def retention(date):
    return calculate_regulatory_ratio(
        CalculateArguments(kind="deadline", deadline_type="aml_retention", base_date=date)
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [("2031-01-31", "2041-01-31"), ("2028-02-29", "2038-02-28")],
)
def test_retention_receipt_only_attests_the_minimum_period(start, end):
    result = retention(start)
    receipt = TurnEvidence().record(result)
    assert receipt["retention_years"] == 10
    assert receipt["start_date"] == receipt["widget"]["start_date"] == start
    assert receipt["earliest_end_date"] == receipt["widget"]["end_date"] == end
    # A date alone establishes neither an investigation nor a duty to extend.
    assert receipt["widget"]["note"] == "仅为日期测算，适用条件另核。"
    assert "调查" not in json.dumps(receipt, ensure_ascii=False)


def render(results, payload):
    evidence = TurnEvidence()
    for result in results:
        evidence.record(result)
    card = "```" + results[0]["widget_type"] + "\n" + json.dumps(payload) + "\n```"
    _, answer = asyncio.run(
        deliver(
            "请核实起算事件。\n\n" + card,
            ChatRequest(question="测算期限"),
            ChatContext(),
            evidence,
            None,
        )
    )
    assert answer.answer.startswith("请核实起算事件。")
    return answer


@pytest.mark.parametrize(
    "labels",
    [
        {},
        {"title": "期限", "start_label": "交易结束", "end_label": "满期对应日"},
        {"title": "只保存一年", "start_label": "开户日", "note": "满期必须销毁"},
        {"note": "另一笔记录保存至 2042-02-17"},
    ],
)
def test_retention_card_attests_dates_only(labels):
    result = retention("2028-02-29")
    answer = render([result, retention("2028-03-01")], result["widget"] | labels)
    assert answer.status == "answered"
    card = json.loads(answer.answer.split("```ui:deadline\n")[1].split("\n```")[0])
    assert card["start_date"] == "2028-02-29" and card["end_date"] == "2038-02-28"
    assert "起算依据" in card["note"]
    assert "调查" not in answer.answer
    assert not any(value in answer.answer for value in labels.values())


@pytest.mark.parametrize(
    "change",
    [
        {"end_date": "2038-03-01"},
        {"start_date": "2028-03-01"},
        {"mode": "calendar"},
        {"ref": "another-turn"},
        {"note": {"year": 2040}},
        {"title": False},
    ],
)
def test_retention_dates_must_match_one_result(change):
    result = retention("2028-02-29")
    answer = render([result, retention("2028-03-01")], result["widget"] | change)
    assert answer.status == "partial"
    assert "```ui:" not in answer.answer


def test_calculator_title_is_rendered_from_tool_only():
    result = calculate_regulatory_ratio(
        CalculateArguments(kind="overdue_classification", overdue_days=7)
    )
    answer = render([result], result["widget"] | {"title": "已达标"})
    assert answer.status == "answered"
    assert result["widget"]["title"] in answer.answer
    assert "已达标" not in answer.answer
