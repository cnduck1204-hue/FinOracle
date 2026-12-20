import asyncio
import json
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import event, select

from app.agent import calculator
from app.agent.articles import ArticleArguments, get_article
from app.agent.context import ChatContext
from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _audit_warnings,
    _source_warnings,
    deliver,
)
from app.models import DocumentChunk
from app.schemas.chat import ChatRequest
from tests.test_graph_build import add_document
from tests.worker_support import run_with_database


@pytest.mark.parametrize("budget", [10_000, 8, 0])
def test_basis_one_snapshot_same_order_and_budget(tmp_path, monkeypatch, budget):
    async def scenario(env):
        title = "测试风险规则"
        basis = [(title, "第二条"), (title, "第一条"), (title, "第四条")]
        monkeypatch.setattr(calculator, "_basis_articles_for", lambda _: basis)
        params = calculator.CalculateArguments(
            kind="overdue_classification", overdue_days=24
        )
        async with env.sessions() as db, db.begin():
            doc, _ = await add_document(
                db, title, chunks=["第一条 但书。", "第二条 适用条件。"]
            )
            for row in await db.scalars(select(DocumentChunk)):
                row.article = row.content.split()[0]
        ref = ChatContext(remaining_chars=budget)
        ctx = ChatContext(remaining_chars=budget)
        async with env.sessions() as db:
            old = [
                await get_article(
                    ArticleArguments(document=d, article=a), [doc.id], db, ref
                )
                for d, a in basis
            ]
            sql = []
            engine = db.bind.sync_engine

            def count(_conn, _cursor, statement, *_):
                sql.append(statement)

            event.listen(engine, "before_cursor_execute", count)
            try:
                result = await calculator.calculate_regulatory_ratio_with_basis(
                    params, [doc.id], db, ctx
                )
            finally:
                event.remove(engine, "before_cursor_execute", count)
            assert result.get("evidence", []) == [
                s for r in old for s in r.get("evidence", [])
            ]
            assert ctx == ref
            assert result["missing_basis"] == [
                f"《{d}》{a}"
                for (d, a), r in zip(basis, old, strict=True)
                if not r.get("evidence_ids")
            ]
            assert len(sql) == 3
            again = await calculator.calculate_regulatory_ratio_with_basis(
                params, [doc.id], db, ctx
            )
            assert "evidence" not in again
            assert again.get("evidence_ids", []) == [
                s["id"] for s in result.get("evidence", [])
            ]
            restricted = await calculator.calculate_regulatory_ratio_with_basis(
                params, [uuid4()], db, ctx
            )
            assert (
                len(restricted["missing_basis"]) == 3
                and "evidence_ids" not in restricted
            )

    run_with_database(tmp_path, scenario)


def test_basis_does_not_pick_ambiguous_or_unpublished_text(tmp_path, monkeypatch):
    async def scenario(env):
        title = "公开规则"
        basis = [(title, "第三条"), (title, "第四条")]
        monkeypatch.setattr(calculator, "_basis_articles_for", lambda _: basis)
        async with env.sessions() as db, db.begin():
            await add_document(
                db,
                title,
                chunks=[
                    "第三条 主文。",
                    "第三条 附录。",
                    "第四条 首段。",
                    "第四条 续段。",
                ],
            )
            await add_document(db, title, status="archived", chunks=["第三条 草案。"])
            for row in await db.scalars(select(DocumentChunk)):
                row.article = row.content.split()[0]
                if row.article == "第四条":
                    row.part_count = 2
                    row.part = row.ordinal - 2
        ctx = ChatContext()
        async with env.sessions() as db:
            r = await calculator.calculate_regulatory_ratio_with_basis(
                calculator.CalculateArguments(
                    kind="overdue_classification", overdue_days=12
                ),
                None,
                db,
                ctx,
            )
            assert r["missing_basis"] == [f"《{title}》第三条"]
            assert [x["content"] for x in r["evidence"]] == [
                "第四条 首段。",
                "第四条 续段。",
            ]
            assert not ctx.article_hits

    run_with_database(tmp_path, scenario)


@pytest.mark.parametrize(
    ("stated", "actual", "warn"),
    [
        ("示范法", "中华人民共和国示范法", False),
        ("示范法", "中华人民共和国示范法（试行）", True),
        ("示范法（试行）", "中华人民共和国示范法", True),
        ("示范法", "其他示范法", True),
        ("示范法", "中华人民共和国示范法实施细则", True),
        ("示范法", "中华人民共和国示范法修正案", True),
    ],
)
def test_only_national_law_prefix_can_be_omitted(stated, actual, warn):
    notes = list(
        _source_warnings(
            f"依据《{stated}》。",
            [{"document": actual, "content": "一般规则"}],
            widget=False,
        )
    )
    assert ("名称不一致" in str(notes)) == warn


def capital():
    return calculator.calculate_regulatory_ratio(
        calculator.CalculateArguments(
            kind="capital_adequacy",
            cet1_capital=11,
            tier1_capital=15,
            total_capital=20,
            risk_weighted_assets=200,
            unit="亿元",
        )
    )


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        ("核心一级、一级、总资本缺口分别为2、1、0.5个百分点。", False),
        ("核心一级、一级、总资本缺口分别为1、2、0.5个百分点。", True),
        ("总资本、一级、核心一级缺口分别约0.5、1、2个百分点。", False),
        ("总资本、一级、核心一级缺口分别为1、2、4亿元。", False),
        ("总资本、一级、核心一级缺口分别为4、2、1亿元。", True),
        ("缺口分别为0.5、1、2个百分点。", False),
        ("一级、总资本缺口分别为1、0.5个百分点。", False),
        ("核心一级、一级、总资本缺口分别为40000、20000、10000万元。", False),
        ("| 指标 | 缺口 |\n|---|---|\n| 核心一级 | 1个百分点 |", True),
        ("| 指标 | 缺口（亿元） |\n|---|---|\n| 核心一级 | 4 |", False),
        ("| 指标 | 缺口（亿元） |\n|---|---|\n| 核心一级 | 1 |", True),
        ("| 指标 | 最低要求缺口 |\n|---|---|\n| 核心一级 | 0个百分点 |", False),
    ],
)
def test_labeled_gap_integrity(text, wrong):
    ev = TurnEvidence()
    ev.record(dict(capital(), evidence=[{"id": 9, "content": "基础规则。"}]))
    notes = _audit_warnings(CandidateBlock(text, ()), ev)
    assert ("逐项测算" in str(notes)) == wrong


def test_multiple_capital_scenarios_must_not_choose_first():
    ev = TurnEvidence()
    for n in (10, 11):
        x = capital()
        x["widget"]["inputs"]["cet1"] = n
        ev.record(dict(x, evidence=[{"id": n, "content": "基础规则。"}]))
    notes = _audit_warnings(
        CandidateBlock("核心一级、一级、总资本缺口分别为1、2、0.5个百分点。", ()), ev
    )
    assert "逐项测算" not in str(notes)


def report_calendar(year):
    return calculator.calculate_regulatory_ratio(
        calculator.CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=year
        )
    )


@pytest.mark.parametrize("kind", ["capital", "deadline"])
@pytest.mark.parametrize("change", ["same", "tamper", "missing", "boolean"])
def test_only_matching_tool_widgets_survive(kind, change):
    result = capital() if kind == "capital" else report_calendar(2034)
    ev = TurnEvidence()
    if change != "missing":
        ev.record(result)
    data = deepcopy(result["widget"])
    if change == "tamper":
        if kind == "capital":
            data["inputs"]["cet1"] = 99
        else:
            data["items"][1]["day"] = "28"
    if change == "boolean":
        if kind == "capital":
            data["inputs"]["rwa"] = True
        else:
            data["items"][0]["day"] = False
    card = (
        "```"
        + result["widget_type"]
        + "\n"
        + json.dumps(data, ensure_ascii=False)
        + "\n```"
    )
    draft = "保留**原有**判断。\n\n" + card
    _, answer = asyncio.run(
        deliver(draft, ChatRequest(question="测试"), ChatContext(), ev, None)
    )
    assert answer.answer.startswith("保留**原有**判断。")
    assert ("```ui:" in answer.answer) == (change == "same")
    if change != "same":
        assert answer.status == "partial" and "卡片" in str(
            answer.evidence_review.notes
        )


@pytest.mark.parametrize("width", [1, 2, 7, 64, 1024])
@pytest.mark.parametrize(
    "opening", ["```ui:calculator", "```ui:deadline", "```\nui:deadline"]
)
def test_unverified_card_never_leaks_into_preview(width, opening):
    from app.agent.delivery import split_stream_text

    text = "甲。\n\n" + opening + '\n{"inputs":{"x":99}}\n```\n\n乙。'
    pending = preview = ""
    for start in range(0, len(text), width):
        part, pending = split_stream_text(pending + text[start : start + width])
        preview += part
    assert not pending
    assert "99" not in preview and "甲。" in preview and "乙。" in preview


def test_boolean_is_not_an_integer_widget_field():
    result = calculator.calculate_regulatory_ratio(
        calculator.CalculateArguments(
            kind="overdue_classification", overdue_days=1, is_technical_overdue=True
        )
    )
    ev = TurnEvidence()
    ev.record(result)
    data = deepcopy(result["widget"])
    data["inputs"]["days"] = True
    bad = "```ui:calculator\n" + json.dumps(data, ensure_ascii=False) + "\n```"
    _, answer = asyncio.run(
        deliver(bad, ChatRequest(question="测试"), ChatContext(), ev, None)
    )
    assert (
        answer.status == "partial"
        and "卡片" in answer.answer
        and "```" not in answer.answer
    )
    assert "引用未通过" not in str(answer.evidence_review.notes)


def test_unverified_widget_does_not_invalidate_other_scenarios():
    ev = TurnEvidence()
    for year in [2033, 2034]:
        result = report_calendar(year)
        ev.record(result)
        if year == 2033:
            card = (
                "```ui:deadline\n"
                + json.dumps(result["widget"], ensure_ascii=False)
                + "\n```"
            )
    draft = card + "\n\n```ui:deadline\n{}\n```"
    _, answer = asyncio.run(
        deliver(draft, ChatRequest(question="测试"), ChatContext(), ev, None)
    )
    assert answer.answer.count("```ui:deadline") == 1 and "2033年度" in answer.answer
    assert answer.status == "partial"


@pytest.mark.parametrize(
    ("statement", "wrong"),
    [
        ("第七条第二项：保证金为12%。", True),
        ("第7条第2项：保证金为12.0％。", True),
        ("第七条第一项：保证金为12%。", False),
        ("第七条第二项：保证金为15%。", False),
        ("第七条第二项：本例保证金为12%。", False),
        ("第七条第二项：并非规定保证金为12%。", False),
        ("第七条第二项：保证金为12万元。", False),
        ("第七条第一项、第二项：保证金分别为12%、15%。", False),
        ("第七条第二项：期限7天。", False),
        ("第七条第二项：保证金为12%，期限7天。", False),
        ("第七条第六项：保证金为12%。", False),
    ],
)
def test_item_local_quantity_never_swaps_numbered_clauses(statement, wrong):
    src = {
        "article": "第七条",
        "content": "第七条 申请期限为7天。\n（一）甲保证金为12%；\n（二）乙保证金为15%。",
    }

    def warning(refs):
        return "项次" in str(list(_source_warnings(statement, refs, widget=False)))

    assert warning([src]) == wrong
    assert not warning([src, src])
    assert not warning([{**src, "content": src["content"] + "\n（二）另有规定。"}])
    assert not warning([{**src, "article": "第八条"}])


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
def test_basis_interruption_does_not_commit_partial_context(
    tmp_path, monkeypatch, mode
):
    from app.agent.articles import DocumentChunkRepository, get_basis_articles

    async def scenario(env):
        async with env.sessions() as db, db.begin():
            await add_document(db, "测试办法", chunks=["第一条 甲。", "第二条 乙。"])
            for r in await db.scalars(select(DocumentChunk)):
                r.article = r.content.split()[0]

        exc = asyncio.CancelledError if mode == "cancel" else TimeoutError

        async def fail(self, ids):
            assert len(ids) == 2
            raise exc()

        ctx = ChatContext()
        monkeypatch.setattr(DocumentChunkRepository, "published_with_context", fail)
        async with env.sessions() as db:
            with pytest.raises(exc):
                await get_basis_articles(
                    [
                        ArticleArguments(document="测试办法", article=f"第{i}条")
                        for i in (1, 2)
                    ],
                    None,
                    db,
                    ctx,
                )
            assert not db.in_transaction() and ctx == ChatContext()

    run_with_database(tmp_path, scenario)


def test_mixed_documents_fall_back_to_exact_scoped_lookups(tmp_path):
    from app.agent.articles import get_basis_articles

    async def scenario(env):
        async with env.sessions() as db, db.begin():
            allow, _ = await add_document(db, "甲办法", chunks=["第一条 条件甲。"])
            await add_document(db, "乙办法", chunks=["第一条 条件乙。"])
            for r in await db.scalars(select(DocumentChunk)):
                r.article = r.content.split()[0]
        async with env.sessions() as db:
            args = [
                ArticleArguments(document=d, article="第一条")
                for d in ("乙办法", "甲办法")
            ]
            denied, ok = await get_basis_articles(args, [allow.id], db, ChatContext())
            assert denied == {"error": "DOCUMENT_NOT_FOUND"}
            assert ok["evidence"][0]["document"] == "甲办法"

    run_with_database(tmp_path, scenario)
