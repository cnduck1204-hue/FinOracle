"""Offline ablations: same-turn exact reuse, tool projection and static contract.

cd backend && .venv/bin/python -m eval.v2_tools
No API credentials, server, model or network. Node uses the installed DSH estimator.
"""

import ast
import asyncio
import json
import subprocess
from pathlib import Path

from sqlalchemy import event, select

from app.agent.context import SYSTEM_PROMPT, ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.tools import (
    _TOOL_SCHEMAS,
    ARTICLE_TOOL,
    CALC_TOOL,
    TOOL_DEFINITIONS,
    ChatTools,
    parse_tool_arguments,
)
from app.models.document import Document, DocumentChunk, DocumentVersion, content_digest
from app.schemas.chat import ChatRequest
from eval.study_panel import BANK, DAY, chunks
from tests.test_articles_label_precompute_phase6 import _seed_db

ROOT = Path(__file__).resolve().parents[1]


def article(label, **options):
    return ARTICLE_TOOL, dict(document=BANK, article=label, **options)


CASES = {
    "neighbor": [
        article("第二十六条", include_related=True),
        article("第二十五条"),
        article("第二十七条"),
        article("第三十条"),
    ],
    "basis": [
        (
            CALC_TOOL,
            dict(
                kind="capital_adequacy",
                cet1_capital=60,
                tier1_capital=80,
                total_capital=100,
                risk_weighted_assets=1000,
            ),
        ),
        article("第二十六条"),
        article("第二十七条"),
    ],
    "expansion": [article("第二十六条"), article("第二十六条", include_related=True)],
    "distinct": [article("第二十六条"), article("第二十七条")],
    "duplicate": [article("第二十六条"), article("第26条")],
    "deadline_missing_basis": [
        (
            CALC_TOOL,
            dict(kind="deadline", deadline_type="periodic_report", fiscal_year=2026),
        )
    ],
}


async def seed():
    labels = {
        "第二十五条",
        "第二十六条",
        "第二十七条",
        "第二十八条",
        "第二十九条",
        "第三十条",
    }
    source = [c for c in chunks("B02") if c.article in labels]
    assert len(source) == len(labels) == len({c.article for c in source})
    engine, sessions = await _seed_db(len(source))
    async with sessions() as db, db.begin():
        doc = await db.scalar(select(Document))
        doc.title = BANK
        version = await db.scalar(select(DocumentVersion))
        version.document_number = "国家金融监督管理总局令2023年第4号"
        version.version_note = "2023年发布"
        rows = await db.scalars(select(DocumentChunk).order_by(DocumentChunk.ordinal))
        for row, chunk in zip(rows, source, strict=True):
            row.article = chunk.article
            row.heading = chunk.heading
            row.chapter = chunk.chapter
            row.section = chunk.section
            row.content = chunk.content
            row.content_sha256 = content_digest(chunk.content)
    return engine, sessions


async def replay():
    engine, sessions = await seed()
    sql = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def count(_conn, _cursor, statement, *_):
        sql.append(statement.split()[0])

    async def run(plan, *, reuse):
        sql.clear()
        context = ChatContext(as_of=DAY)
        visible = TurnEvidence()
        receipts = []
        decisions = []
        remaining = []
        async with sessions() as db:
            tools = ChatTools(ChatRequest(question="核实各项监管要求。"), db, None, {})
            for name, args in plan:
                if not reuse:  # Ablation: no exact-hit shortcut, no change to evidence.
                    context.article_hits.clear()
                result = await tools.execute(
                    name, parse_tool_arguments(name, args), context
                )
                for source in result.get("evidence", []):
                    key = source["id"]
                    alias = f"e{key:016x}"
                    visible.by_original[key] = alias
                    visible.by_alias[alias] = key
                receipts.append([name, visible.record(result)])
                decisions.append(tools.last_budget["decision"])
                remaining.append(tools.remaining_calls)
        return dict(
            requests=len(plan),
            executions=len(tools.executed),
            decisions=decisions,
            remaining=remaining,
            selects=sql.count("SELECT"),
            sources=len(visible.sources),
        ), receipts

    try:
        cases, inputs = {}, []
        for key, plan in CASES.items():
            before, expected = await run(plan, reuse=False)
            after, actual = await run(plan, reuse=True)
            assert actual == expected, key
            assert all("error" not in item for _, item in actual) or key == "duplicate"
            cases[key] = dict(before=before, after=after)
            # DSH appends the post-decision budget before sending the receipt.
            # Hold it fixed across transport arms; a reused hit costs no lookup.
            for (name, result), remaining in zip(
                actual, after["remaining"], strict=True
            ):
                inputs.append([name, {**result, "remaining_tool_calls": remaining}])
        return cases, inputs
    finally:
        await engine.dispose()


def baseline_contract():
    # Both files were unchanged from 269100f at study start. Recover the old
    # prompt as data (never execute historical code) and reinsert null defaults.
    source = subprocess.check_output(
        ["git", "show", "269100f:backend/app/agent/context.py"], cwd=ROOT
    )
    prompt = next(
        node.value.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and node.targets[0].id == "SYSTEM_PROMPT"
    )
    definitions = []
    for name, (schema, desc) in _TOOL_SCHEMAS.items():
        params = schema.model_json_schema()
        for field in [params, *params["properties"].values()]:
            field.pop("title", None)
        definitions.append(
            dict(
                type="function",
                function=dict(name=name, description=desc, parameters=params),
            )
        )
    return dict(prompt=prompt, tools=definitions)


if __name__ == "__main__":
    cases, inputs = asyncio.run(replay())
    payload = dict(
        receipts=inputs,
        before=baseline_contract(),
        after=dict(prompt=SYSTEM_PROMPT, tools=TOOL_DEFINITIONS),
    )
    metrics = subprocess.check_output(
        ["node", "eval/v2_tools.mjs"], cwd=ROOT, input=json.dumps(payload).encode()
    )
    print(
        json.dumps(
            dict(gateway=cases, **json.loads(metrics)), indent=2, ensure_ascii=False
        )
    )
