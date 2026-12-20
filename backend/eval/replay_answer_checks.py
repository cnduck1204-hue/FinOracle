"""Offline, local-only replay of terminal drafts with their own recorded tool receipts.

Run `python -m eval.replay_answer_checks <archive> [--output <new-private-file>]`
from backend. No network, LLM, search client, database or remote embeddings.
The archived final diff widget is the only available copy of that server receipt.
This tests delivery and source binding, not the integrity of the original corpus.
"""

import argparse
import asyncio
import json
import re
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from app.agent.citations import CitationBuilder
from app.agent.context import ChatContext, VersionEvidence
from app.agent.delivery import TurnEvidence, deliver
from app.schemas.chat import (
    ChatReference,
    ChatRequest,
    ChatResponse,
    ChatVersionReference,
)


def _records(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]


def _restore(trace: dict, original: dict, messages: list[dict]):
    context = ChatContext(as_of=date.fromisoformat(trace["as_of"]))
    aliases = {k: v for t in trace["tools"] for k, v in t["visible"].items()}
    evidence = TurnEvidence(
        by_original={v: k for k, v in aliases.items()}, by_alias=aliases
    )
    references = {}
    metadata = {
        (c["document"]["id"], c["version"]["id"], c["kind"]): c
        for c in original["citations"]
    }
    for message in messages:
        if message["role"] != "tool":
            continue
        receipt = json.loads(message["content"])
        for source in receipt.get("evidence", []):
            ref = source["id"] = aliases[source["id"]]
            key = (
                source["document_id"],
                source["version_id"],
                "version" if isinstance(ref, str) else "chunk",
            )
            if key not in metadata:
                continue
            c = metadata[key]
            if isinstance(ref, str):
                diff = bool(source.get("diff_articles"))
                context.version_evidence[ref] = VersionEvidence(
                    UUID(key[1]),
                    source["requested_version_found"],
                    "diff" if diff else "status",
                )
                references[ref] = ChatVersionReference.model_validate(c)
                if diff:
                    match = re.search(
                        r"```ui:version-diff\n(.*?)\n```", original["answer"], re.S
                    )
                    if match:
                        context.diff_widgets[ref] = json.loads(match[1])
            elif source.get("content") and source.get("truncated") is False:
                context.evidence_ids.add(ref)
                same = next(
                    (
                        row
                        for row in original["citations"]
                        if row.get("chunk_id") == ref
                    ),
                    {},
                )
                references[ref] = ChatReference(
                    document=c["document"],
                    version=c["version"],
                    article=source["article"],
                    chunk_id=ref,
                    content=source["content"],
                    section=same.get("section", ""),
                    heading=source.get("heading", ""),
                    chapter=same.get("chapter", ""),
                    page_start=same.get("page_start"),
                    page_end=same.get("page_end"),
                )
        for name in ("related_articles", "relations", "changes", "repealed_documents"):
            for item in receipt.get(name, []):
                if item.get("evidence_id") is not None:
                    item["evidence_id"] = aliases[item["evidence_id"]]
        if receipt.get("version_evidence_id"):
            receipt["version_evidence_id"] = aliases[receipt["version_evidence_id"]]
        if "evidence_ids" in receipt:
            receipt["evidence_ids"] = [aliases[v] for v in receipt["evidence_ids"]]
        evidence.record(receipt)
    return context, evidence, references


async def replay_one(terminal: dict, ledger: list[dict]) -> tuple[str, ChatResponse]:
    payload = terminal["payload"]
    trace = payload["trace"]
    rows = [r for r in ledger if r["rid"] == trace["request_id"]]
    (start,) = [r for r in rows if r["event"] == "start"]
    request = ChatRequest.model_validate(start["request"])
    messages = next(
        r["request"]["messages"]
        for r in reversed(rows)
        if r["event"] == "send" and "messages" in r["request"]
    )
    context, evidence, sources = _restore(trace, payload["result"], messages)

    async def read(builder, requested):
        return {
            k: v
            for k, v in sources.items()
            if k in requested
            and (not request.document_ids or v.document.id in request.document_ids)
        }

    with patch.object(CitationBuilder, "load_sources", read):
        paragraphs, result = await deliver(
            trace["draft"], request, context, evidence, None
        )
    if result.answer != "\n\n".join(
        p.text for p in paragraphs
    ) or result != ChatResponse.model_validate_json(result.model_dump_json()):
        raise ValueError("Terminal text or persisted result mismatch")
    numbers = {c.number for c in result.citations}
    if re.search(r"e[0-9a-f]{16}\]", result.answer) or any(
        not set(check.citations) <= numbers
        or (check.state == "verified" and not check.citations)
        for check in result.checks or []
    ):
        raise ValueError("Unbound check or leaked internal marker")
    return start["id"], result


async def main(archive: Path, output: Path | None):
    ledger = _records(archive / "ledger.jsonl")
    results = {}
    for record in _records(archive / "terminal.jsonl"):
        name, result = await replay_one(record, ledger)
        if name in results:
            raise ValueError("Duplicate sample ID")
        results[name] = result.model_dump(mode="json")
        print(
            name,
            result.status,
            [c.state for c in result.checks or []],
            len(result.citations),
        )
    if output:
        with output.open("x", encoding="utf8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.archive, args.output))
