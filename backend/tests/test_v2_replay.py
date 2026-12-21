"""API contract and quality gates shared with the timing panel; no Node or model."""

import json

from eval.v2_replay import CASES, distribution
from eval.v2_replay import mock_bridge as mock_bridge
from eval.v2_replay import replay as replay
from eval.v2_replay import search as search
from eval.v2_replay import session_owner as session_owner


def test_nearest_rank_keeps_misses_out_of_timing():
    assert distribution([None, None]) == {"n": 0}
    assert distribution([None, *range(1, 21)]) == {"n": 20, "p50": 10, "p95": 19}


def test_offline_panel_keeps_claims_references_and_interactive_boundary(replay):
    for key, case in CASES.items():
        row, clocks = replay(key, "preview-v2")
        assert row["cites_all"], key
        if case.reject:
            assert row["contained"], key
            assert clocks["verified"] is None, key
        elif key == "CALENDAR":
            assert row["checks"] == ["verified"]
            calendar = json.loads(
                row["answer"].split("```ui:deadline\n")[1].split("```")[0]
            )
            assert [(i["month"], i["day"], i["title"]) for i in calendar["items"]] == [
                ("2026年8月", "31", "2026年中期报告"),
                ("2027年4月", "30", "2026年年度报告"),
            ]
        else:
            assert row["target"], key
        if key in {"QUOTE", "SPACED", "BATCH", "CHECKLIST", "TAIL", "H01", "H08"}:
            assert clocks["verified"] == clocks["paragraph"] < clocks["done"]
            assert row["model_steps"] == 0 and row["tool_steps"] == 1
        if key in {"FOLLOW", "MIN", "GAP", "EXCEPTION"}:
            assert row["model_steps"] and row["preview_count"]
        if key == "OUTSIDE":
            assert not row["references"] and clocks["verified"] is None
        if key in {"MIN", "SOL", "GAP", "LEV"}:
            assert row["review"] == "needs_review", key
