"""Offline cross-over: replay all four frozen drafts through one delivery version."""

import asyncio
import json
from unittest.mock import patch
from uuid import UUID

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.citations import CitationBuilder
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver
from app.rag.parsing.parameters import ParseRequest
from app.schemas.chat import ChatReference, ChatRequest
from app.services.document_parsing import parse_document
from eval.study_panel import DAY, ROOT
from eval.v2_replay_cases import CASES, DOCUMENTS


def fixture(key):
    case = CASES[key]
    code = case.basis[0][0]
    doc, edition, start = DOCUMENTS[code]
    (path,) = (ROOT / "data/regulations").glob(f"{code}_*.*")
    chunks = parse_document(
        path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    ).chunks
    refs = []
    for i, (source, label) in enumerate(case.basis, 1):
        assert source == code
        (chunk,) = (c for c in chunks if c.article == label)
        refs.append(
            ChatReference(
                chunk_id=i,
                article=label,
                content=chunk.content,
                document=dict(id=UUID(int=1), title=doc, issuer=None),
                version=dict(
                    id=UUID(int=2),
                    document_number=None,
                    version_note=edition,
                    published_date=None,
                    effective_date=start,
                    validity_status="effective",
                    source_url=None,
                ),
                chapter="",
                section="",
                heading="",
                page_start=None,
                page_end=None,
            )
        )
    context = ChatContext(as_of=DAY)
    aliases = {r.chunk_id: f"e{r.chunk_id:016x}" for r in refs}
    evidence = TurnEvidence(
        by_original=aliases, by_alias={v: k for k, v in aliases.items()}
    )
    tool = calculate_regulatory_ratio(CalculateArguments(**case.calculate))
    receipt = evidence.record(
        dict(tool, evidence=context.add_evidence(refs), remaining_tool_calls=5)
    )
    return receipt, refs, context, evidence


def replay():
    book = ROOT / "docs/finoracle-study/requests.jsonl"
    journal = [json.loads(line) for line in book.read_text().splitlines()[94:102]]
    assert len(journal) == 8
    for row, end in zip(journal[::2], journal[1::2], strict=True):
        key = row["question"]
        result = end["result"]
        assert row["n"] == end["n"] and result["finish_reason"] == "stop"
        _, refs, context, evidence = fixture(key)

        async def load(_builder, ids):
            return {ref.chunk_id: ref for ref in refs if ref.chunk_id in ids}

        draft = result["text"]
        with patch.object(CitationBuilder, "load_sources", load):
            paragraphs, answer = asyncio.run(
                deliver(
                    draft,
                    ChatRequest(question=CASES[key].question),
                    context,
                    evidence,
                    None,
                )
            )
        assert answer.answer == "\n\n".join(p.text for p in paragraphs)
        yield dict(
            n=row["n"],
            experiment=row["experiment"],
            input=result["usage"]["prompt_tokens"],
            cache_miss=result["usage"]["prompt_cache_miss_tokens"],
            output=result["usage"]["completion_tokens"],
            first_ms=result["first_content_ms"],
            total_ms=result["total_ms"],
            draft_ui=draft.count("```ui:"),
            final_ui=answer.answer.count("```ui:"),
            draft_extension="顺延" in draft,
            final_extension="顺延" in answer.answer,
            citations=[c.article for c in answer.citations],
            status=answer.status,
            review=answer.evidence_review.state,
            answer=answer.answer,
        )


def test_rebuilt_calculations():
    rows = list(replay())
    assert [r["n"] for r in rows] == [48, 49, 50, 51]
    for i, r in enumerate(rows):
        assert r["final_ui"] == 1 and not r["final_extension"]
        assert r["answer"] == rows[i ^ 1]["answer"]
        assert r["citations"] == (
            ["第二十六条", "第二十七条"] if i < 2 else ["第十三条"]
        )


if __name__ == "__main__":
    print(json.dumps(list(replay()), ensure_ascii=False, indent=2))
