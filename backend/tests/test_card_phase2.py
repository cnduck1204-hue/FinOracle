"""Phase 2 tests: Tier 2 streaming partial JSON and ephemeral tool_preview SSE frames."""


from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.delivery import split_draft_stream, tool_preview_payload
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


def test_split_draft_stream_streams_tier2_incrementally_and_hides_aliases():
    alias = "e0123456789abcdef"
    chunks = [
        '前文。\n\n```ui:timeline\n{"events":[',
        '{"date":"2024","title":"发布","basis":"第六条 [[',
        alias + ']]"},',
        '{"date":"2025","title":"修订"}]}\n```\n',
        '后文。\n\n```ui:chart\n{"labels":["Q1"',
    ]
    pending = ""
    fence = None
    out = ""
    for chunk in chunks:
        visible, pending, fence = split_draft_stream(pending + chunk, fence)
        out += visible

    assert "```ui:timeline\n" in out
    assert '{"date":"2024","title":"发布","basis":"第六条 "}' in out
    assert '{"date":"2025","title":"修订"}' in out
    assert alias not in out
    assert "[[" not in out
    assert "ui:chart" not in out
    assert pending.startswith("\n```ui:chart")
    assert fence is None


def test_split_draft_stream_holds_partial_closing_fence_until_newline():
    visible, pending, fence = split_draft_stream('{"events":[]}\n```', ("ui:timeline", "```"))
    assert visible == '{"events":[]}'
    assert pending == "\n```"
    assert fence == ("ui:timeline", "```")

    visible2, pending2, fence2 = split_draft_stream(pending + "\n后文", fence)
    assert visible2 == "\n```\n后文"
    assert pending2 == ""
    assert fence2 is None


def test_split_draft_stream_handles_tilde_fences_and_withholds_tier1_and_tier3():
    v1, p1, f1 = split_draft_stream('~~~ui:checklist\n{"items":[{"text":"核对"}', None)
    assert "~~~ui:checklist\n" in v1 and '{"text":"核对"}' in v1 and f1 == ("ui:checklist", "~~~")
    v2, p2, f2 = split_draft_stream(']}\n~~~\n', f1)
    assert p2 == "" and f2 is None and "]}\n~~~\n" in v2

    for kind in ("ui:metric-cards", "ui:chart", "ui:evidence-matrix", "ui:calculator", "ui:deadline"):
        vis, pend, active = split_draft_stream(f'```{kind}\n{{"a":1', None)
        assert vis == "" and pend.startswith(f"```{kind}") and active is None

    # Held compliance-sensitive blocks keep trailing prose pending until done.
    for kind in ("ui:metric-cards", "ui:evidence-matrix"):
        raw = f'前文。\n\n```{kind}\n{{"items":[]}}\n```\n\n后文。'
        vis, pend, active = split_draft_stream(raw, None)
        assert vis == "前文。\n"
        assert f"```{kind}" in pend and "后文。" in pend
        assert active is None

    # Closed ui:chart is released complete so the chart renders before trailing prose.
    chart_raw = '前文。\n\n```ui:chart\n{"labels":["Q1"],"series":[]}\n```\n\n后文。'
    vis, pend, active = split_draft_stream(chart_raw, None)
    assert "```ui:chart\n" in vis and "后文。" in vis and pend == "" and active is None


def test_tool_preview_payload_respects_basis_and_calendar_guards():
    solv = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency", core_capital=80, actual_capital=150, minimum_capital=100
        )
    )
    assert tool_preview_payload("calculate_regulatory_ratio", solv) == (
        "ui:calculator",
        solv["widget"],
    )
    assert tool_preview_payload(
        "calculate_regulatory_ratio", dict(solv, missing_basis=["第八条"])
    ) is None
    assert tool_preview_payload(
        "calculate_regulatory_ratio", dict(solv, error="INVALID_TOOL_ARGUMENTS")
    ) is None

    retention = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="aml_retention", base_date="2028-02-29"
        )
    )
    kind, spec = tool_preview_payload("calculate_regulatory_ratio", retention)
    assert kind == "ui:deadline"
    assert spec == {
        "mode": "span",
        "title": "日期测算",
        "start_date": "2028-02-29",
        "end_date": "2038-02-28",
        "note": "仅展示测算日期，请另行核实起算依据及适用条件。",
    }

    periodic = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=2026
        )
    )
    assert tool_preview_payload("calculate_regulatory_ratio", periodic) is None

    diff_widget = {"title": "对比", "base_label": "旧", "target_label": "新", "items": []}
    assert tool_preview_payload(
        "compare_document_versions", {"widget": diff_widget}
    ) == ("ui:version-diff", diff_widget)


def _stub_calc_with_basis(monkeypatch):
    from app.agent import tools as tools_module

    async def fake_calc(args, *_rest):
        return calculate_regulatory_ratio(args)

    monkeypatch.setattr(tools_module, "calculate_regulatory_ratio_with_basis", fake_calc)


def test_stream_waits_for_delivery_before_appending_calculator_card(
    search, mock_bridge, monkeypatch
):
    _stub_calc_with_basis(monkeypatch)

    async def frames(*_args):
        yield {"type": "start", "attempt": 1}
        yield {
            "type": "tool",
            "id": "calc-1",
            "name": "calculate_regulatory_ratio",
            "arguments": {
                "kind": "overdue_classification",
                "overdue_days": 95,
            },
        }
        yield {
            "type": "text",
            "text": '前文。\n\n```ui:timeline\n{"events":[{"date":"2024","title":"发布"}',
        }
        yield {"type": "text", "text": "]}\n```\n"}
        yield {
            "type": "done",
            "text": '前文。\n\n```ui:timeline\n{"events":[{"date":"2024","title":"发布"}]}\n```',
        }

    mock_bridge(frames)
    wire = search.client.post(
        URL,
        json={"question": "请测算并整理时间轴"},
        headers={"X-Answer-Delivery": "preview-v2"},
    ).text
    assert list(event_payloads(wire, "tool_preview")) == []

    deltas = "".join(d["text"] for d in event_payloads(wire, "answer_delta"))
    assert "```ui:timeline\n" in deltas
    assert '{"date":"2024","title":"发布"}' in deltas
    assert list(event_payloads(wire, "card_placeholder")) == []

    done = event_payload(wire, "done")
    assert done["answer"].count("```ui:calculator\n") == 1
    assert done["answer"].index("前文。") < done["answer"].index("```ui:calculator\n")
    sid = event_payload(wire, "turn")["session_id"]
    assert "tool_preview" not in search.client.get(f"{SESSIONS}/{sid}").text


def test_stream_skips_calculator_card_when_multiple_distinct_calcs_arrive(
    search, mock_bridge, monkeypatch
):
    _stub_calc_with_basis(monkeypatch)

    async def frames(*_args):
        yield {"type": "start", "attempt": 1}
        yield {
            "type": "tool",
            "id": "calc-1",
            "name": "calculate_regulatory_ratio",
            "arguments": {"kind": "overdue_classification", "overdue_days": 45},
        }
        yield {
            "type": "tool",
            "id": "calc-2",
            "name": "calculate_regulatory_ratio",
            "arguments": {"kind": "overdue_classification", "overdue_days": 120},
        }
        yield {"type": "done", "text": "已分别测算两笔贷款。"}

    mock_bridge(frames)
    wire = search.client.post(
        URL,
        json={"question": "请对比两笔逾期贷款"},
        headers={"X-Answer-Delivery": "preview-v2"},
    ).text
    assert list(event_payloads(wire, "tool_preview")) == []
    done = event_payload(wire, "done")
    assert "```ui:calculator" not in done["answer"]
