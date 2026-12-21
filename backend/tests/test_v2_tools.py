"""Offline, no model or retrieval provider is used."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from app.agent.context import ChatContext
from app.agent.tools import (
    _TOOL_SCHEMAS,
    ARTICLE_TOOL,
    TOOL_DEFINITIONS,
    ArticleArguments,
    ChatTools,
)
from app.schemas.chat import ChatRequest
from eval.v2_tools import replay


def test_sql_and_receipt_equivalence():
    cases, _ = asyncio.run(replay())
    for key, saved in (("neighbor", 3), ("basis", 2)):
        before, after = cases[key].values()
        assert before["executions"] - after["executions"] == saved
        assert before["selects"] - after["selects"] == 3 * saved
        assert before["requests"] == after["requests"]
        assert after["decisions"].count("reuse") == saved
    for key in ("distinct", "expansion", "duplicate", "deadline_missing_basis"):
        assert cases[key]["before"] == cases[key]["after"]


def test_schema_removes_only_nonfunctional_annotations():
    for definition in TOOL_DEFINITIONS:
        function = definition["function"]
        schema = _TOOL_SCHEMAS[function["name"]][0].model_json_schema()
        expected = deepcopy(schema)
        for field in [expected, *expected["properties"].values()]:
            field.pop("title", None)
            if "default" in field and field["default"] is None:
                del field["default"]
        assert function["parameters"] == expected


@pytest.mark.parametrize(
    "kwargs,kind",
    [
        ({}, "truncated"),
        ({}, "not_visible"),
        ({}, "not_unique"),
        ({"document": "规则乙"}, "other_document"),
        ({"article": "第二条"}, "other_article"),
        ({"start_ordinal": 3}, "ordinal"),
        ({"include_related": True}, "expansion"),
    ],
)
def test_no_reuse_outside_the_same_complete_lookup(kwargs, kind):
    ctx = ChatContext(evidence_ids={8}, article_hits={("规则甲", "第1条"): 8})
    if kind == "truncated":
        ctx.truncated_ids.add(8)
    if kind == "not_visible":
        ctx.evidence_ids.clear()
    if kind == "not_unique":
        ctx.article_hits.clear()
    args = ArticleArguments(**({"document": "规则甲", "article": "第一条"} | kwargs))
    tools = ChatTools(ChatRequest(question="请核实制度规定"), None, None, {})
    tools._dispatch = AsyncMock(return_value={"error": "DOCUMENT_NOT_FOUND"})
    result = asyncio.run(tools.execute(ARTICLE_TOOL, args, ctx))
    tools._dispatch.assert_awaited_once_with(args, ctx)
    assert result == {"error": "DOCUMENT_NOT_FOUND"}


def test_reuse_works_at_budget_boundary_and_does_not_enable_repeat_loops():
    ctx = ChatContext(evidence_ids={8}, article_hits={("规则甲", "第1条"): 8})
    tools = ChatTools(
        ChatRequest(question="请核实条文"), None, None, {}, max_tool_executions=0
    )
    args = ArticleArguments(document="规则甲", article="第1条")
    before = deepcopy(ctx)
    assert asyncio.run(tools.execute(ARTICLE_TOOL, args, ctx)) == {
        "evidence": [],
        "evidence_ids": [8],
        "truncated": False,
    }
    assert tools.remaining_calls == 0 and ctx == before
    assert tools.last_budget["decision"] == "reuse"
    assert (
        asyncio.run(tools.execute(ARTICLE_TOOL, args, ctx))["error"]
        == "ALREADY_SEARCHED"
    )
    expanded = args.model_copy(update={"include_related": True})
    assert (
        asyncio.run(tools.execute(ARTICLE_TOOL, expanded, ctx))["error"]
        == "TOOL_BUDGET_EXHAUSTED"
    )
