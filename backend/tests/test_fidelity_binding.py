"""The Markdown spelling must not select a different verification path."""

import asyncio
import json

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver, split_stream_text
from app.schemas.chat import ChatRequest


@pytest.fixture(params=["deadline", "overdue_classification"])
def result(request):
    if request.param == "deadline":
        args = CalculateArguments(
            kind="deadline", deadline_type="aml_retention", base_date="2028-02-29"
        )
    else:
        args = CalculateArguments(kind=request.param, overdue_days=114)
    return calculate_regulatory_ratio(args)


def check(markdown, *results):
    turn = TurnEvidence()
    for item in results:
        turn.record(item)
    _, response = asyncio.run(
        deliver(
            markdown,
            ChatRequest(question="测算"),
            ChatContext(),
            turn,
            None,
        )
    )
    return response


@pytest.mark.parametrize(
    "mark, gap, close",
    [
        ("```", "", "```"),
        ("```", " ", "```"),
        ("~~~", "", "~~~"),
        ("~~~~", "\t", "~~~~~"),
        ("```", "\n", "```"),
    ],
)
def test_same_turn_card_or_neutral_rejection(result, mark, gap, close):
    kind = result["widget_type"]
    data = json.dumps(result["widget"], ensure_ascii=False)
    opening = mark + gap + (kind.upper() if not gap else kind)
    raw = f"前文。\n\n{opening}\n{data}\n{close}\n\n后文。"
    valid = check(raw, result)
    assert valid.status == "answered"
    assert valid.answer.count(f"```{kind}\n") == 1
    assert valid.answer.endswith("后文。")
    rejected = check(raw)
    assert rejected.status == "partial" and data not in rejected.answer
    assert "卡片" in rejected.answer and rejected.answer.endswith("后文。")
    # Include the cut after the opening space and every split in the label.
    for offset in range(len(raw) + 1):
        left, tail = split_stream_text(raw[:offset])
        right, pending = split_stream_text(tail + raw[offset:])
        assert not pending and "{" not in left + right, offset
        assert "前文。" in left + right and "后文。" in left + right


def test_noncanonical_card_still_rejects_duplicate_or_extra_fields(result):
    data = json.dumps(result["widget"])
    for extra in ['"ref":"another-turn"', '"title":"untrusted"']:
        raw = f"~~~ {result['widget_type']}\n{data[:-1]}, {extra}}}\n~~~"
        response = check(raw, result)
        assert response.status == "partial" and extra not in response.answer


@pytest.mark.parametrize("prefix", ["说明。\n[1]", "说明。\n<span>", "```bad`\n\n"])
def test_cleanup_cannot_create_an_unverified_card(result, prefix):
    opening = "```" + result["widget_type"]
    raw = prefix + opening + "\n" + json.dumps(result["widget"]) + "\n```"
    answer = check(raw)
    assert opening not in answer.answer
    assert answer.status == "partial"
    assert "卡片" in str(answer.evidence_review.notes)
    if prefix.startswith("说明"):
        assert "说明。" in answer.answer


def test_malformed_ui_does_not_gain_a_closing_fence(result):
    raw = f"说明。\n\n~~~ {result['widget_type']}\n{json.dumps(result['widget'])}"
    assert check(raw, result).answer == "说明。"
