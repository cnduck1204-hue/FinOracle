import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.agent import calculator, tools
from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.citations import reference_from_chunk
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.tools import ChatTools, parse_tool_arguments, tool_summary
from app.models import DocumentChunk, DocumentVersion
from app.repositories.documents import DocumentChunkRepository
from app.schemas.chat import ChatRequest
from tests.test_graph_agent_tool import COMPLIANCE, seed
from tests.test_graph_build import add_document
from tests.worker_support import run_with_database


def test_search_does_not_block_other_topics_or_hide_reused_hits(tmp_path, monkeypatch):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            doc, ver = await add_document(session, COMPLIANCE, chunks=["第一条 合规。"])
            chunk = await session.scalar(select(DocumentChunk))
            ref = reference_from_chunk(chunk, ver, doc)
        search = AsyncMock(
            side_effect=[
                SimpleNamespace(results=rows) for rows in ([], [], [ref], [ref])
            ]
        )
        monkeypatch.setattr(tools, "search", search)
        executor = ChatTools(
            ChatRequest(question="查询"), None, SimpleNamespace(all=list), {}
        )
        context, aliases = ChatContext(), TurnEvidence()
        results = []
        for query in ("缺失一", "缺失二", "金融机构合规", "合规管理办法"):
            args = parse_tool_arguments(tools.SEARCH_TOOL, {"query": query})
            results.append(
                aliases.record(await executor.execute(tools.SEARCH_TOOL, args, context))
            )
        assert search.await_count == 4
        assert results[3]["evidence"] == []
        assert results[3]["evidence_ids"] == [results[2]["evidence"][0]["id"]]

    run_with_database(tmp_path, scenario)


def test_relation_sources_respect_selected_scope(tmp_path):
    async def scenario(env):
        _, main, _ = await seed(env)
        async with env.sessions() as session:
            executor = ChatTools(
                ChatRequest(question="谁引用了它", document_ids=[main.id]),
                session,
                None,
                {},
            )
            args = parse_tool_arguments(tools.RELATED_TOOL, {"document": COMPLIANCE})
            result = await executor.execute(tools.RELATED_TOOL, args, ChatContext())
        assert result["relations"]
        assert {item["document_id"] for item in result["evidence"]} == {str(main.id)}
        assert all(item["direction"] == "outgoing" for item in result["relations"])
        repeal = next(r for r in result["relations"] if r["relation"] == "repeals")
        assert repeal["counterpart"]["document_id"] is None
        assert repeal["counterpart"]["validity_status"] is None

    run_with_database(tmp_path, scenario)


def test_related_articles_load_locations_once(tmp_path, monkeypatch):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            await add_document(
                session, COMPLIANCE, chunks=["第一条 总则。", "第二条 依照第一条。"]
            )
            for chunk in await session.scalars(select(DocumentChunk)):
                chunk.article = chunk.content.split()[0]
                chunk.chapter = chunk.article
        async with env.sessions() as session:
            locations = AsyncMock(
                wraps=DocumentChunkRepository(session).article_locations
            )
            monkeypatch.setattr(DocumentChunkRepository, "article_locations", locations)
            executor = ChatTools(ChatRequest(question="关联条文"), session, None, {})
            args = parse_tool_arguments(
                tools.ARTICLE_TOOL,
                {"document": COMPLIANCE, "article": "第1条", "include_related": True},
            )
            result = await executor.execute(tools.ARTICLE_TOOL, args, ChatContext())
            assert result["related_articles"][0]["article"] == "第二条"
            assert locations.await_count == 1

    run_with_database(tmp_path, scenario)


def test_evidence_ids_survive_article_then_diff_by_uuid(tmp_path):
    async def scenario(env):
        old, main, _ = await seed(env)
        async with env.sessions() as session, session.begin():
            for doc in (old, main):
                version = await session.scalar(
                    select(DocumentVersion).where(DocumentVersion.document_id == doc.id)
                )
                rows = list(
                    await session.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.version_id == version.id
                        )
                    )
                )
                version.chunk_count = len(rows)
                for row in rows:
                    row.article = row.content.split()[0]
        async with env.sessions() as session:
            executor = ChatTools(ChatRequest(question="核对变动"), session, None, {})
            context, aliases = ChatContext(), TurnEvidence()
            args = {"document": str(main.id), "article": "第1条"}

            async def call(name):
                result = await executor.execute(
                    name, parse_tool_arguments(name, args), context
                )
                return aliases.record(result)

            first = await call(tools.ARTICLE_TOOL)
            diff = await call(tools.COMPARE_VERSIONS_TOOL)
            assert diff["changes"][0]["evidence_id"] == first["evidence"][0]["id"]
            assert diff["changes"][0]["article"] == "第一条"
            assert len(diff["evidence"]) == 1  # 本轮已读过条文，只需新增版本依据

    run_with_database(tmp_path, scenario)


def test_explicit_edition_is_not_an_applicability_year(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, ver = await add_document(session, COMPLIANCE)
            ver.published_date = date(2018, 1, 1)
            ver.effective_date = date(2019, 1, 1)
        async with env.sessions() as session:
            executor = ChatTools(ChatRequest(question="查指定版本"), session, None, {})
            for hint, found in (("2020年版", False), ("2020年", True)):
                args = parse_tool_arguments(
                    tools.STATUS_TOOL, {"document": COMPLIANCE, "version_hint": hint}
                )
                result = await executor.execute(tools.STATUS_TOOL, args, ChatContext())
                assert result["evidence"][0]["requested_version_found"] is found

    run_with_database(tmp_path, scenario)


def test_outline_keeps_focus_when_evidence_space_is_low(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            await add_document(
                session, COMPLIANCE, chunks=["第一条 总则。", "第二条 监督。"]
            )
        async with env.sessions() as session:
            executor = ChatTools(ChatRequest(question="目录"), session, None, {})
            args = parse_tool_arguments(
                tools.OUTLINE_TOOL, {"document": COMPLIANCE, "focus": "监督"}
            )
            result = await executor.execute(
                tools.OUTLINE_TOOL, args, ChatContext(remaining_chars=7)
            )
            assert "监督" in result["evidence"][0]["content"]

    run_with_database(tmp_path, scenario)


def test_outline_does_not_choose_first_short_title_match(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            for issuer in ("甲机关", "乙机关"):
                await add_document(
                    session, f"{issuer}关于印发《乙管理办法》的通知", chunks=["正文"]
                )
        async with env.sessions() as session:
            executor = ChatTools(ChatRequest(question="查目录"), session, None, {})
            args = parse_tool_arguments(tools.OUTLINE_TOOL, {"document": "乙管理办法"})
            result = await executor.execute(tools.OUTLINE_TOOL, args, ChatContext())
            assert result["error"] == "DOCUMENT_AMBIGUOUS"

    run_with_database(tmp_path, scenario)


@pytest.mark.parametrize(
    ("inputs", "threshold"),
    [
        (
            dict(
                kind="capital_adequacy", total_capital=7.999, risk_weighted_assets=100
            ),
            8,
        ),
        (dict(kind="solvency", core_capital=49.999, minimum_capital=100), 50),
        (dict(kind="solvency", actual_capital=99.999, minimum_capital=100), 100),
    ],
)
def test_threshold_checks_precede_rounding(inputs, threshold):
    metric = calculate_regulatory_ratio(CalculateArguments(**inputs))["metrics"][0]
    assert metric["meets_minimum"] is False
    assert metric["value_pct"] < threshold


def test_incomplete_ratio_cannot_satisfy_three_requirements():
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency", actual_capital=100, minimum_capital=100, risk_rating="B"
        )
    )
    assert "三项指标均达标" not in result["summary"]
    assert "widget" not in result


def test_ratio_reuses_previous_article_and_reports_missing_basis(monkeypatch):
    async def scenario():
        lookup = AsyncMock(
            return_value=[
                {"evidence": [], "evidence_ids": [13]},
                {"error": "ARTICLE_NOT_FOUND"},
            ]
        )
        monkeypatch.setattr(calculator, "get_basis_articles", lookup)
        executor = ChatTools(ChatRequest(question="资本充足率"), None, None, {})
        args = CalculateArguments(
            kind="capital_adequacy", total_capital=10.5, risk_weighted_assets=100
        )
        context = ChatContext(evidence_ids={13})
        result = await executor.execute(tools.CALC_TOOL, args, context)
        lookup.assert_awaited_once()
        requests, scope, _, passed_context = lookup.await_args.args
        assert [item.article for item in requests] == ["第26条", "第27条"]
        assert scope is None and passed_context is context
        assert result["evidence_ids"] == [13]
        assert result["missing_basis"] == ["《商业银行资本管理办法》第二十七条"]
        assert "widget" not in result

    asyncio.run(scenario())


def test_impaired_credit_does_not_emit_days_only_widget():
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="overdue_classification", credit_impaired=True, expected_loss_pct=50
        )
    )
    assert result["classification_floor"] == "可疑类"
    assert result["overdue_days"] is None
    assert "widget" not in result


def test_decimal_buffer_threshold_is_not_rounded_down():
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="capital_adequacy",
            total_capital=10.5,
            risk_weighted_assets=100,
            surcharge_pct=0.0001,
        )
    )
    assert result["metrics"][0]["with_buffer_pct"] == 10.5001
    assert result["meets_with_buffer"] is False


@pytest.mark.parametrize(
    "args",
    [
        dict(kind="overdue_classification"),
        dict(kind="deadline", deadline_type="aml_retention", base_date="9999-01-01"),
    ],
)
def test_uncomputable_parameters_return_structured_errors(args):
    assert (
        calculate_regulatory_ratio(CalculateArguments(**args))["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )


def test_partial_reuse_reports_missing_evidence():
    summary = tool_summary(tools.REUSE_TOOL, {"evidence_ids": [1], "unavailable": 2})
    assert "2 条不可复核" in summary


def test_diff_does_not_guess_between_multiple_predecessors(tmp_path, monkeypatch):
    from app.repositories.graph import GraphRepository

    async def scenario(env):
        old, main, other = await seed(env)
        async with env.sessions() as session, session.begin():
            for version in await session.scalars(select(DocumentVersion)):
                version.chunk_count = 2 if version.document_id == main.id else 1
        edges = [
            SimpleNamespace(source_document_id=main.id, target_document_id=doc.id)
            for doc in (old, other)
        ]
        monkeypatch.setattr(
            GraphRepository, "visible_touching", AsyncMock(return_value=edges)
        )
        async with env.sessions() as session:
            executor = ChatTools(
                ChatRequest(question="新旧制度差异"), session, None, {}
            )
            name = tools.COMPARE_VERSIONS_TOOL
            args = parse_tool_arguments(name, {"document": COMPLIANCE})
            result = await executor.execute(name, args, ChatContext())
            assert result["error"] == "DOCUMENT_AMBIGUOUS"
            assert {doc["document_id"] for doc in result["documents"]} == {
                str(old.id),
                str(other.id),
            }

    run_with_database(tmp_path, scenario)


@pytest.mark.parametrize("rating", ["BAD", "A或C"])
def test_unclear_rating_never_becomes_a_pass(rating):
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency",
            actual_capital=100,
            core_capital=60,
            minimum_capital=100,
            risk_rating=rating,
        )
    )
    assert result["error"] == "INVALID_TOOL_ARGUMENTS"
