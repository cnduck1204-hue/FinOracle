"""Public frozen counterfactuals: mock tool messages -> one generation -> real deliver.

Only the in-memory source loader is fixed. This fixture is NOT a live permissions check.
"""

import asyncio
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from uuid import UUID

from app.agent.citations import CitationBuilder
from app.agent.context import SYSTEM_PROMPT, ChatContext
from app.agent.delivery import TurnEvidence, deliver
from app.agent.regulatory_evidence import (
    _EDITIONS,
    BANK,
    FUND,
    INSURANCE,
    RISK,
    verified_basis,
)
from app.agent.tools import TOOL_DEFINITIONS
from app.rag.parsing.parameters import ParseRequest
from app.schemas.chat import ChatReference, ChatRequest
from app.services.document_parsing import parse_document

ROOT = Path(__file__).resolve().parents[2]
DAY = date(2026, 12, 21)
MIN = "《商业银行资本管理办法》第二十六条的最低资本要求是多少？"
B = "先给带依据的结论；有三项以上同口径已核实指标需并读时优先用 ui:metric-cards，避免再列表；单值、缺证或例外无法保留时只用文字。不得省略条件、单位或引用。"
C = "只写完整、简短的文字结论和依据，保留条件、单位与例外。不要输出 UI 或 JSON。"
D = (
    C
    + "若有三项以上同口径已核实指标需并读，且无缺证或例外遗漏，另起末行写 [metrics] 表示展示意图，否则不写。"
)


@lru_cache
def panel():
    questions = {
        r["id"]: r["question"]
        for r in map(
            json.loads,
            (ROOT / "backend/eval/finoracle_pareto.jsonl").read_text().splitlines(),
        )
    }
    return {
        "MIN": (MIN, BANK, "B02", ("第二十六条",)),
        "LEV": (
            "《商业银行资本管理办法》第三十条对杠杆率有何要求？",
            BANK,
            "B02",
            ("第三十条",),
        ),
        "SOL": (
            "《保险公司偿付能力管理规定》第八条的达标条件有哪些？",
            INSURANCE,
            "I02",
            ("第八条",),
        ),
        "H08": (questions["H08"], FUND, "S05", ("第八十六条", "第八十七条")),
        "H10": (
            questions["H10"],
            RISK,
            "B04",
            ("第十条", "第十一条", "第十二条", "第十三条"),
        ),
        "GAP": (
            MIN + "仅依据本条，未达到的罚款金额是多少？",
            BANK,
            "B02",
            ("第二十六条",),
        ),
    }


@lru_cache
def chunks(code):
    path = next((ROOT / "data/regulations").glob(code + "_*.md"))
    return parse_document(
        path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    ).chunks


def fixture(q):
    question, title, code, labels = panel()[q]
    edition, effective, _ = _EDITIONS[title]
    refs = []
    doc = int.from_bytes(code.encode(), "big")
    for c in chunks(code):
        if c.article in labels:
            refs.append(
                ChatReference(
                    chunk_id=c.ordinal + 1,
                    document=dict(id=UUID(int=doc), title=title, issuer=None),
                    version=dict(
                        id=UUID(int=doc + 1),
                        document_number=None,
                        version_note=edition,
                        published_date=None,
                        effective_date=effective,
                        validity_status="effective",
                        source_url=None,
                    ),
                    chapter="",
                    section="",
                    article=c.article,
                    heading="",
                    content=c.content,
                    page_start=None,
                    page_end=None,
                )
            )
    context = ChatContext(as_of=DAY)
    aliases = {r.chunk_id: f"e{i:016x}" for i, r in enumerate(refs, 1)}
    evidence = TurnEvidence(
        by_original=aliases, by_alias={alias: k for k, alias in aliases.items()}
    )
    evidence.record({"evidence": context.add_evidence(refs)})
    if not verified_basis(title, labels, evidence.sources, DAY):
        raise ValueError("Unreviewed or missing public article")
    return question, refs, context, evidence


def payload(q, arm):
    question, refs, _, ev = fixture(q)
    prompt = SYSTEM_PROMPT
    if arm == "B":
        prompt += "\n" + B
    if arm in ("C", "D"):
        prompt = prompt.split("仅在有帮助时附加")[0] + (C if arm == "C" else D)
    prompt += f"\n当前业务日期（Asia/Shanghai）：{DAY}。本轮最多查询 6 次。"
    calls, results = [], []
    for i, r in enumerate(refs):
        args = dict(document=r.document.title, article=r.article)
        calls.append(
            dict(
                id=f"call_{i}",
                type="function",
                function=dict(
                    name="get_article", arguments=json.dumps(args, ensure_ascii=False)
                ),
            )
        )
        source = ev.sources[ev.by_original[r.chunk_id]]
        results.append(
            dict(
                role="tool",
                tool_call_id=f"call_{i}",
                content=json.dumps({"evidence": [source]}, ensure_ascii=False),
            )
        )
    return dict(
        messages=[
            dict(role="system", content=prompt),
            dict(role="user", content=question),
            dict(role="assistant", content="", tool_calls=calls),
            *results,
        ],
        tools=TOOL_DEFINITIONS,
        temperature=0.2,
        max_tokens=768,
        thinking={"type": "disabled"},
        stream=True,
        stream_options={"include_usage": True},
    )


def review(q, text):
    question, refs, context, ev = fixture(q)

    async def load(builder, ids):
        return {r.chunk_id: r for r in refs if r.chunk_id in ids}

    text = re.sub(r"\n\[metrics\]\s*$", "", text)
    with patch.object(CitationBuilder, "load_sources", load):
        start = perf_counter()
        paragraphs, result = asyncio.run(
            deliver(text, ChatRequest(question=question), context, ev, None)
        )
        duration = round((perf_counter() - start) * 1000, 3)
    assert result.answer == "\n\n".join(p.text for p in paragraphs)
    return result, duration


if __name__ == "__main__":
    for q in panel():
        question, refs, _, ev = fixture(q)
        text = "\n\n".join(
            r.content + "[[" + ev.by_original[r.chunk_id] + "]]" for r in refs
        )
        res, ms = review(q, text)
        print(q, [r.article for r in refs], res.status, len(res.citations), ms)
