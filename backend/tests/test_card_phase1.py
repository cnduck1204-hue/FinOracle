"""Phase 1 tests: controlled calculation auto-append, drop logs, and stream placeholders."""

import asyncio
import json
import logging

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.context import ChatContext
from app.agent.delivery import (
    TurnEvidence,
    deliver,
    pending_ui_card_kind,
    split_stream_text,
)
from app.schemas.chat import ChatRequest
from tests.test_chat_api import (
    SESSIONS,
    URL,
    event_payload,
    event_payloads,
)
from tests.test_chat_api import (
    mock_bridge as mock_bridge,
)
from tests.test_chat_api import (
    mock_dsh as mock_dsh,
)
from tests.test_chat_api import (
    session_owner as session_owner,
)
from tests.test_search_api import search as search


def _deliver(markdown, *results, question="请测算指标", caplog=None):
    evidence = TurnEvidence()
    for item in results:
        evidence.record(item)
    _, response = asyncio.run(
        deliver(markdown, ChatRequest(question=question), ChatContext(), evidence, None)
    )
    return response


def test_auto_appends_unique_calculator_cards_without_model_fence(caplog):
    cases = [
        CalculateArguments(
            kind="solvency",
            core_capital=80,
            actual_capital=150,
            minimum_capital=100,
            risk_rating="A",
        ),
        CalculateArguments(
            kind="capital_adequacy",
            cet1_capital=60,
            tier1_capital=80,
            total_capital=100,
            risk_weighted_assets=1000,
        ),
        CalculateArguments(kind="overdue_classification", overdue_days=95),
    ]
    for args in cases:
        tool = calculate_regulatory_ratio(args)
        with caplog.at_level(logging.INFO, logger="app.agent.delivery"):
            caplog.clear()
            answer = _deliver("以上为测算说明，请另核实适用条件。", tool)
        assert answer.status == "answered"
        assert answer.answer.count("```ui:calculator\n") == 1
        card = json.loads(answer.answer.split("```ui:calculator\n")[1].split("\n```")[0])
        assert card == tool["widget"]
        assert "chat_delivery_calc_card_auto_appended" in caplog.text


def test_auto_appends_sanitized_aml_retention_span_card():
    tool = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="aml_retention", base_date="2028-02-29"
        )
    )
    answer = _deliver("已按满十年对应日期推算。", tool)
    assert answer.status == "answered"
    assert answer.answer.count("```ui:deadline\n") == 1
    card = json.loads(answer.answer.split("```ui:deadline\n")[1].split("\n```")[0])
    assert card == {
        "mode": "span",
        "title": "日期测算",
        "start_date": "2028-02-29",
        "end_date": "2038-02-28",
        "note": "仅展示测算日期，请另行核实起算依据及适用条件。",
    }


def test_skips_auto_append_when_calendar_multiple_missing_basis_or_duplicate(caplog):
    periodic = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=2026
        )
    )
    with caplog.at_level(logging.INFO, logger="app.agent.delivery"):
        caplog.clear()
        ans_cal = _deliver("请核对年度口径。", periodic)
    assert "```ui:" not in ans_cal.answer
    assert "reason=requires_review" in caplog.text

    solv_a = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency", core_capital=80, actual_capital=150, minimum_capital=100
        )
    )
    solv_b = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency", core_capital=40, actual_capital=90, minimum_capital=100
        )
    )
    with caplog.at_level(logging.INFO, logger="app.agent.delivery"):
        caplog.clear()
        ans_multi = _deliver("已分别测算两家。", solv_a, solv_b)
    assert "```ui:" not in ans_multi.answer
    assert "reason=multiple_cards" in caplog.text

    missing_basis = dict(solv_a, missing_basis=["《保险公司偿付能力管理规定》第八条"])
    with caplog.at_level(logging.INFO, logger="app.agent.delivery"):
        caplog.clear()
        ans_miss = _deliver("缺少部分依据。", missing_basis)
    assert "```ui:" not in ans_miss.answer
    assert "reason=missing_basis" in caplog.text

    card_json = json.dumps(solv_a["widget"], ensure_ascii=False)
    ans_dup = _deliver(f"说明。\n\n```ui:calculator\n{card_json}\n```", solv_a)
    assert ans_dup.answer.count("```ui:calculator\n") == 1


def test_skips_auto_append_and_logs_without_raw_body_on_dropped_ui_fence(caplog):
    tool = calculate_regulatory_ratio(
        CalculateArguments(kind="overdue_classification", overdue_days=45)
    )
    secret_body = '{"secret_business_text":"do-not-log"}'
    with caplog.at_level(logging.INFO, logger="app.agent.delivery"):
        caplog.clear()
        answer = _deliver(f"说明。\n\n```ui:metric-cards\n{secret_body}", tool)
    assert answer.answer == "说明。"
    assert "chat_delivery_unclosed_ui_fence_dropped kind=ui:metric-cards" in caplog.text
    assert "reason=delivery_guard" in caplog.text
    assert "do-not-log" not in caplog.text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", None),
        ("```ui:ti", None),
        ("```ui:timeline", None),
        ("\n```ui:timeline\n{\"events\":", "ui:timeline"),
        ("~~~ UI:CHART \n{\"labels\":", "ui:chart"),
        ("```ui:metric-cards\n", "ui:metric-cards"),
    ],
)
def test_pending_ui_card_kind(raw, expected):
    assert pending_ui_card_kind(raw) == expected


def test_pending_ui_card_kind_tracks_split_stream_text():
    _, pending = split_stream_text("结论如下。\n\n```ui:chart\n{\"labels\":[\"Q1\"")
    assert pending_ui_card_kind(pending) == "ui:chart"
    _, closed = split_stream_text(
        "结论如下。\n\n```ui:chart\n{\"labels\":[\"Q1\"],\"series\":[]}\n```\n"
    )
    assert pending_ui_card_kind(closed) is None


def test_stream_emits_ephemeral_card_placeholder_and_clears_on_close(search, mock_bridge):
    async def frames(*_args):
        yield {"type": "start", "attempt": 1}
        yield {"type": "text", "text": "前文。\n\n```ui:chart\n{\"labels\":["}
        yield {"type": "text", "text": "\"Q1\"],\"series\":[]}\n```\n"}
        yield {"type": "done", "text": "前文。\n\n```ui:chart\n{\"labels\":[\"Q1\"],\"series\":[]}\n```"}

    mock_bridge(frames)
    wire = search.client.post(
        URL,
        json={"question": "请绘制图表"},
        headers={"X-Answer-Delivery": "preview-v2"},
    ).text
    placeholders = list(event_payloads(wire, "card_placeholder"))
    assert placeholders == [{"kind": "ui:chart"}, {"kind": None}]
    sid = event_payload(wire, "turn")["session_id"]
    assert "card_placeholder" not in search.client.get(f"{SESSIONS}/{sid}").text
