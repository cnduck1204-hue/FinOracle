import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent import outline
from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.context import ChatContext
from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _version_prose_consistent,
    split_stream_text,
)
from app.agent.outline import OutlineArguments, get_document_outline
from app.agent.tools import parse_tool_arguments


def test_calculate_capital_adequacy_meets_min_but_short_on_buffer():
    args = parse_tool_arguments(
        "calculate_regulatory_ratio",
        {
            "kind": "capital_adequacy",
            "cet1_capital": 60,
            "tier1_capital": 80,
            "total_capital": 100,
            "risk_weighted_assets": 1000,
        },
    )
    assert isinstance(args, CalculateArguments)
    result = calculate_regulatory_ratio(args)
    assert "error" not in result
    assert result["meets_minimum"] is True
    assert result["meets_with_buffer"] is False
    ratios = {m["key"]: m["value_pct"] for m in result["metrics"]}
    assert ratios == {"cet1_ratio": 6.0, "tier1_ratio": 8.0, "total_ratio": 10.0}
    assert result["widget_type"] == "ui:calculator"
    assert result["widget"]["inputs"]["rwa"] == 1000


def test_calculate_solvency_rating_failure_makes_overall_noncompliant():
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency",
            core_capital=80,
            actual_capital=150,
            minimum_capital=100,
            risk_rating="C",
        )
    )
    assert "error" not in result
    assert result["risk_rating_meets_minimum"] is False
    assert "不达标" in result["summary"]


def test_calculate_overdue_classification_boundaries_and_exceptions():
    # Exactly 90 days -> NOT > 90 -> 关注类 (not 次级类!)
    at_90 = calculate_regulatory_ratio(
        CalculateArguments(kind="overdue_classification", overdue_days=90)
    )
    assert at_90["classification_floor"] == "关注类"
    assert at_90["widget"]["kind"] == "overdue_classification"

    # 91 days -> > 90 -> 次级类
    at_91 = calculate_regulatory_ratio(
        CalculateArguments(kind="overdue_classification", overdue_days=91)
    )
    assert at_91["classification_floor"] == "次级类"

    # 3 days technical overdue -> 7-day exception -> 正常类
    tech = calculate_regulatory_ratio(
        CalculateArguments(
            kind="overdue_classification", overdue_days=3, is_technical_overdue=True
        )
    )
    assert tech["classification_floor"] == "正常类"

    # Multi-condition: 100 days + credit impaired + 60% ECL -> takes stricter 可疑类
    multi = calculate_regulatory_ratio(
        CalculateArguments(
            kind="overdue_classification",
            overdue_days=100,
            credit_impaired=True,
            expected_loss_pct=60.0,
        )
    )
    assert multi["classification_floor"] == "可疑类"


def test_calculate_deadlines_periodic_report_and_aml_retention():
    reports = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=2026
        )
    )
    assert reports["interim_report_deadline"] == "2026-08-31"
    assert reports["annual_report_deadline"] == "2027-04-30"
    assert reports["widget_type"] == "ui:deadline"

    retention = calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="aml_retention", base_date="2026-06-15"
        )
    )
    assert retention["earliest_end_date"] == "2036-06-15"
    assert retention["widget"]["mode"] == "span"


def test_split_stream_text_hides_unfinished_ui_fence_and_releases_completed():
    incomplete = '结论如下。\n\n```ui:metric-cards\n{"items":[{"label":"A"'
    visible, pending = split_stream_text(incomplete)
    assert visible == "结论如下。\n"
    assert pending.startswith("\n```ui:metric-cards")

    complete = '结论如下。\n\n```ui:metric-cards\n{"items":[]}\n```\n\n后续文字。'
    visible2, pending2 = split_stream_text(complete)
    assert "```ui:metric-cards" in visible2
    assert "后续文字。" in visible2
    assert pending2 == ""


def test_version_prose_consistent_allows_aligned_prose_but_flags_conflicts():
    ev = TurnEvidence()
    recorded = ev.record(
        {
            "evidence": [
                {
                    "id": "v1",
                    "requested_version_found": True,
                    "validity_status": "repealed",
                },
                {
                    "id": "v2",
                    "requested_version_found": True,
                    "validity_status": "effective",
                },
            ]
        }
    )
    v_repealed = recorded["evidence"][0]["id"]
    v_effective = recorded["evidence"][1]["id"]

    # Aligned prose on repealed version -> allowed to stay natural
    assert (
        _version_prose_consistent(
            CandidateBlock(f"2012年试行办法已于2024年废止。[[{v_repealed}]]", (v_repealed,)),
            ev,
        )
        is True
    )
    # Contradictory prose ("现行有效" on repealed, or "已废止" on effective) -> blocked/replaced
    assert (
        _version_prose_consistent(
            CandidateBlock(f"该办法目前现行有效。[[{v_repealed}]]", (v_repealed,)),
            ev,
        )
        is False
    )
    assert (
        _version_prose_consistent(
            CandidateBlock(f"该办法已废止。[[{v_effective}]]", (v_effective,)),
            ev,
        )
        is False
    )


def test_get_document_outline_returns_chapters_and_focus_evidence(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _run():
        doc_id, ver_id = uuid4(), uuid4()
        doc = SimpleNamespace(
            id=doc_id, title="保险公司偿付能力管理规定", issuer="银保监会"
        )
        ver = SimpleNamespace(
            id=ver_id,
            document_number="银保监会令2021年第1号",
            version_note="2021年发布",
            published_date=date(2021, 1, 25),
            effective_date=date(2021, 3, 1),
            expiry_date=None,
            validity_status="effective",
            source_url="https://example.test/solvency",
        )
        chunks = [
            SimpleNamespace(
                id=1,
                ingest="structured",
                chapter="第一章 总则",
                section="",
                article="第一条",
                heading="",
                page_start=1,
                page_end=1,
                content="第一条 为加强偿付能力监管制定本规定。",
            ),
            SimpleNamespace(
                id=2,
                ingest="structured",
                chapter="第二章 偿付能力监管指标",
                section="",
                article="第八条",
                heading="",
                page_start=2,
                page_end=2,
                content="第八条 保险公司同时符合核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上为达标公司。",
            ),
            SimpleNamespace(
                id=3,
                ingest="structured",
                chapter="第五章 监管措施",
                section="",
                article="第二十六条",
                heading="",
                page_start=6,
                page_end=6,
                content="第二十六条 对偿付能力不达标公司采取监管谈话、限制分红等监管措施。",
            ),
        ]

        class _FakeSession:
            def begin(self):
                class _Ctx:
                    async def __aenter__(self_inner):
                        return None

                    async def __aexit__(self_inner, exc_type, exc, tb):
                        return False

                return _Ctx()

        class _FakeVerRepo:
            def __init__(self, _s):
                pass

            match_published_reference = AsyncMock(
                return_value=[
                    SimpleNamespace(
                        document_id=doc_id,
                        title=doc.title,
                        version_id=ver_id,
                        document_number=ver.document_number,
                    )
                ]
            )
            published_with_document = AsyncMock(return_value=[(ver, doc)])

        class _FakeChunkRepo:
            def __init__(self, _s):
                pass

            all_for_version = AsyncMock(return_value=chunks)

        monkeypatch.setattr(outline, "DocumentVersionRepository", _FakeVerRepo)
        monkeypatch.setattr(outline, "DocumentChunkRepository", _FakeChunkRepo)

        ctx = ChatContext()
        res = await get_document_outline(
            OutlineArguments(document="保险公司偿付能力管理规定", focus="监管措施"),
            None,
            _FakeSession(),  # type: ignore[arg-type]
            ctx,
        )
        assert "error" not in res
        assert len(res["chapters"]) == 3
        assert len(res["evidence"]) == 3
        assert any("第二十六条" in e["article"] for e in res["evidence"])

    asyncio.run(_run())
