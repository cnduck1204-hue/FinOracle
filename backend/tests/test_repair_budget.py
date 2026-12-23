import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from app.agent import tools
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.tools import ChatTools, parse_tool_arguments
from app.models import DocumentChunk
from app.schemas.chat import ChatRequest
from tests.test_graph_build import add_document
from tests.worker_support import run_with_database

OLD = "示范披露规则（试行）"


def test_comparison_reserves_old_text_and_reuses_complete_neighbors(
    tmp_path, monkeypatch
):
    async def scenario(env):
        async with env.sessions() as db, db.begin():
            _, version = await add_document(
                db, OLD, chunks=["第一条 对象。", "第二条 例外。"]
            )
            version.validity_status = "repealed"
            for row in await db.scalars(select(DocumentChunk)):
                row.article = row.content.split()[0]
                row.chapter = "第一章"
        search = AsyncMock(return_value=SimpleNamespace(results=[]))
        monkeypatch.setattr(tools, "search", search)
        context = ChatContext()
        aliases = TurnEvidence()
        async with env.sessions() as db:
            executor = ChatTools(
                ChatRequest(question=f"新版与《{OLD}》的区别？"),
                db,
                SimpleNamespace(all=list),
                {},
                max_tool_executions=6,
            )

            async def call(tool, **kwargs):
                return aliases.record(
                    await executor.execute(
                        tool, parse_tool_arguments(tool, kwargs), context
                    )
                )

            await call(tools.STATUS_TOOL, document=OLD)
            for index in range(4):
                await call(tools.SEARCH_TOOL, query=f"补查主题{index}")
            result = await call(tools.SEARCH_TOOL, query=f"{OLD} 第一条 适用范围")
            first = await call(
                tools.ARTICLE_TOOL, document=OLD, article="第1条", include_related=True
            )
            second = await call(
                tools.ARTICLE_TOOL, document=OLD, article="第2条", include_related=True
            )
            assert "TOOL_BUDGET_EXHAUSTED" not in (
                first.get("error"),
                second.get("error"),
            )
            assert executor.remaining_calls == 0
            assert search.await_count == 4
            ids = {
                x["article"]: x["id"]
                for item in (result, first)
                for x in item.get("evidence", [])
            }
            assert second["evidence_ids"] == [ids["第二条"]]
            assert executor.last_budget["decision"] == "reuse"
            assert executor.last_budget["remaining_after"] == 0

    run_with_database(tmp_path, scenario)


def test_single_version_search_keeps_full_budget(monkeypatch):
    async def scenario():
        search = AsyncMock(return_value=SimpleNamespace(results=[]))
        monkeypatch.setattr(tools, "search", search)
        executor = ChatTools(
            ChatRequest(question="现行披露要求？"),
            None,
            SimpleNamespace(all=list),
            {},
            max_tool_executions=6,
        )
        ctx = ChatContext()
        for i in range(7):
            result = await executor.execute(
                tools.SEARCH_TOOL, tools.SearchArguments(query=f"披露要求{i}"), ctx
            )
        assert search.await_count == 6
        assert not any(c.args[0].include_repealed for c in search.await_args_list)
        assert result["error"] == "TOOL_BUDGET_EXHAUSTED"
        assert executor.last_budget["remaining_before"] == 0

    asyncio.run(scenario())


def test_version_reservation_preserves_calls_and_excerpt_space(monkeypatch):
    async def scenario():
        executor = ChatTools(
            ChatRequest(question=f"比较《{OLD}》与现行规则"),
            None,
            None,
            {},
            max_tool_executions=3,
        )
        ctx = ChatContext(remaining_chars=2300)

        async def dispatch(args, context):
            if isinstance(args, tools.StatusArguments):
                return {"evidence": [{"document": OLD, "validity_status": "repealed"}]}
            if args.include_repealed:
                assert context.remaining_chars == 2000
            else:
                assert context.remaining_chars == 300
            context.remaining_chars = 0
            return {"evidence": []}

        monkeypatch.setattr(executor, "_dispatch", dispatch)
        await executor.execute(
            tools.STATUS_TOOL, tools.StatusArguments(document=OLD), ctx
        )
        await executor.execute(
            tools.SEARCH_TOOL, tools.SearchArguments(query="现行规则"), ctx
        )
        assert ctx.remaining_chars == 2000
        blocked = await executor.execute(
            tools.SEARCH_TOOL, tools.SearchArguments(query="补查现行规则"), ctx
        )
        assert blocked["error"] == "ARTICLE_LOOKUP_RESERVED"
        assert executor.remaining_calls == 1
        await executor.execute(
            tools.SEARCH_TOOL, tools.SearchArguments(query=f"{OLD} 披露时间"), ctx
        )
        assert executor.last_budget["reason"] == "historical_search"
        assert ctx.remaining_chars == executor.remaining_calls == 0

    asyncio.run(scenario())


def test_ambiguous_or_truncated_neighbors_never_reused(tmp_path):
    async def scenario(env):
        async with env.sessions() as db, db.begin():
            await add_document(
                db,
                OLD,
                chunks=[
                    "第一条 对象。",
                    "第二条 甲。",
                    "第二条 乙。",
                    "第三条 " + "长" * 1500,
                ],
            )
            for row in await db.scalars(select(DocumentChunk)):
                row.article = row.content.split()[0]
                row.chapter = "第一章"
        async with env.sessions() as db:
            executor = ChatTools(
                ChatRequest(question="比较新旧规则"),
                db,
                None,
                {},
                max_tool_executions=6,
            )
            ctx = ChatContext()

            async def lookup(article, related=False):
                return await executor.execute(
                    tools.ARTICLE_TOOL,
                    tools.ArticleArguments(
                        document=OLD, article=article, include_related=related
                    ),
                    ctx,
                )

            await lookup("第一条", True)
            assert (await lookup("第二条"))["error"] == "ARTICLE_AMBIGUOUS"
            assert (await lookup("第三条"))["truncated"]
            assert executor.remaining_calls == 3

    run_with_database(tmp_path, scenario)
