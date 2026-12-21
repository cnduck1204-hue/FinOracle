"""Read-only, offline ASGI experiment. See docs/finoracle-study/v2/replay.md."""

import json
import math
import os
import re
import socket
import subprocess
from datetime import date
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import pytest

import tests.conftest  # noqa: F401 -- disable local settings before loading app
from app.agent import dsh
from app.agent.context import ChatContext
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.document import content_digest
from app.rag.parsing.parameters import ParseRequest
from app.services.document_parsing import parse_document
from eval.v2_replay_cases import CASES, DOCUMENTS
from tests.test_chat_api import SESSIONS, URL, event_payload, tool_frame
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search

ROOT = Path(__file__).resolve().parents[2]
DAY = date(2026, 12, 21)
CLOCKS = (
    "first_text",
    "preview",
    "conclusion",
    "verified",
    "paragraph",
    "component",
    "done",
    "total",
)


def encoded(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _seed(search):
    # Distinct initial IDs make version/document corruption visible in a replay.
    expected = {pair for case in CASES.values() for pair in case.basis}
    rows = {}
    with search.db() as db:
        for i, (code, (title, edition, effective)) in enumerate(DOCUMENTS.items(), 1):
            (path,) = (ROOT / "data/regulations").glob(f"{code}_*.*")
            parsed = parse_document(
                path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
            )
            doc = Document(id=UUID(int=2 * i), title=title)
            db.add(doc)
            db.flush()
            version = DocumentVersion(
                id=UUID(int=2 * i + 1),
                document_id=doc.id,
                status="published",
                file_name=path.name,
                file_type=path.suffix[1:],
                size_bytes=path.stat().st_size,
                sha256=sha256(path.read_bytes()).hexdigest(),
                object_key=code,
                parse_options={},
                validity_status="effective",
                version_note=edition,
                effective_date=date.fromisoformat(effective),
            )
            db.add(version)
            db.flush()
            for chunk in parsed.chunks:
                key = code, chunk.article
                if key not in expected:
                    continue
                assert key not in rows, f"ambiguous source {key}"
                row = DocumentChunk(
                    id=1000 * i + chunk.ordinal,
                    version_id=version.id,
                    document_id=doc.id,
                    ordinal=chunk.ordinal,
                    chapter=chunk.chapter,
                    article=chunk.article,
                    content=chunk.content,
                    content_sha256=content_digest(chunk.content),
                    sources=["text"],
                )
                db.add(row)
                rows[key] = row
        db.commit()
    assert rows.keys() == expected
    return rows


def _history():
    ledger = ROOT / "docs/finoracle-study/requests.jsonl"
    data = ledger.read_bytes().splitlines(keepends=True)[:94]
    assert (
        sha256(b"".join(data)).hexdigest()
        == "2281e969e0c05165a963ec5c418d62805ba7b0ecf07b24918500970127c82b30"
    )
    return {
        r["n"]: r["result"] for r in map(json.loads, data) if r["event"] == "finish"
    }


def _draft(case, receipts, sources, history):
    aliases = [e["id"] for r in receipts.values() for e in r["evidence"]]
    assert len(aliases) == len(case.basis)
    if isinstance(case.draft, int):
        text = history[case.draft]["text"]
        return re.sub(
            r"\[\[e([\da-f]{16})\]\]",
            lambda m: f"[[{aliases[int(m[1], 16) - 1]}]]",
            text,
        )
    if case.draft:
        return re.sub(r"@(\d)", lambda m: f"[[{aliases[int(m[1]) - 1]}]]", case.draft)
    return "\n\n".join(
        "".join(sources[key].content.split()) + f"[[{alias}]]"
        for key, alias in zip(case.basis, aliases, strict=True)
    )


def _flat(text):
    # Gold clauses must be visible in prose, not hidden in a JSON payload.
    return re.sub(r"[\s*>]", "", re.sub(r"```ui:.*?```", "", text, flags=re.S))


def _citations(done, case, sources):
    actual = set()
    numbers = set()
    expected = {sources[key].id: key for key in case.basis}
    for ref in done["citations"]:
        key = expected[ref["chunk_id"]]
        row = sources[key]
        title, edition, effective = DOCUMENTS[key[0]]
        assert ref["article"] == key[1] and ref["document"]["title"] == title
        assert ref["document"]["id"] == str(row.document_id)
        assert ref["version"]["id"] == str(row.version_id)
        assert ref["version"]["version_note"] == edition
        assert ref["version"]["effective_date"] == effective
        assert ref["version"]["validity_status"] == "effective"
        assert ref["number"] not in numbers
        numbers.add(ref["number"])
        actual.add(key)
    assert numbers == set(map(int, re.findall(r"\[(\d+)\]", done["answer"])))
    assert all(set(c["citations"]) <= numbers for c in done.get("checks") or [])
    return actual == set(case.basis)


def _render(records):
    # Reuse the target version's ChatAnswer; never infer UI from JSON arrival.
    frames = {k: v["result"].pop("render") for k, v in records.items()}
    ui = Path(__file__).with_name("v2_replay_ui.mjs")
    rows = json.loads(
        subprocess.check_output(
            ["node", str(ui)], input=encoded(frames).encode(), timeout=60
        )
    )
    for key, row in rows.items():
        record = records[key]
        result = record["result"]
        result.update(row)
        if result["contained"] is not None:
            result["contained"] &= not row["widget"]
        for sample in record["ms"]:
            if row["widget"]:
                sample["component"] = sample[
                    "paragraph" if row["live_widget"] else "done"
                ]
                assert sample["component"] is not None
            if key == "CALENDAR" and row["widget"] == "deadline":
                assert row["facts"] == ["2026-08-31", "2027-04-30"]
                # A calendar-only date is useful only once rendered, not as JSON.
                sample["conclusion"] = sample["conclusion"] or sample["component"]
                result["conditions"] = all(
                    label in result["answer"] for label in ("中期报告", "年度报告")
                )
                result["target"] = result["conditions"] and result["cites_all"]


def _score(case, events, done, sources, total):
    clocks = {"total": total}
    body = ""
    live = None
    preview_count = 0
    for name, at, data in events:
        if name == "answer_delta" and data["text"].strip():
            clocks.setdefault("preview", at)
            clocks.setdefault("first_text", at)
            preview_count += 1
        if name not in {"paragraph", "done"}:
            continue
        if name == "paragraph":
            clocks.setdefault("paragraph", at)
            if not body:
                live = {**data, "answer": data["text"]}
            body += data["text"] + "\n\n"
        else:
            clocks["done"] = at
            if body:
                assert body.rstrip() == data["answer"].rstrip()
            body = data["answer"]
        if body.strip():
            clocks.setdefault("first_text", at)
        if case.conclusion and case.conclusion in _flat(body):
            clocks.setdefault("conclusion", at)
        if any(
            c["state"] == "verified" and c["citations"]
            for c in data.get("checks") or []
        ):
            clocks.setdefault("verified", at)
    model, tool = (
        sum(n == kind and d["state"] == "running" for n, _, d in events)
        for kind in ("model", "tool")
    )
    assert "done" in clocks and tool > 0
    if model:
        assert preview_count, "Lost all delta frames"
        assert clocks["preview"] < clocks.get("paragraph", clocks["done"])
    if live and live.get("checks"):
        assert all(
            live[k] == done[k]
            for k in (
                "answer",
                "checks",
                "citations",
                "as_of",
                "verified",
                "evidence_review",
                "status",
            )
        )
    text = _flat(body)
    assert "[[e" not in text
    citation_ok = _citations(done, case, sources)
    if not case.basis:
        assert done["status"] == "insufficient_evidence"
    contained = None
    if case.reject:
        contained = (
            case.reject not in text
            and done["status"] == "partial"
            and any(
                c["state"] in {"conflict", "insufficient"}
                for c in done.get("checks") or []
            )
            and done["evidence_review"]["state"] == "needs_review"
            and citation_ok
        )
    conditions = all(c in text for c in case.conditions) if case.conditions else None
    return {
        "status": done["status"],
        "answer": body,
        "checks": [c["state"] for c in done.get("checks") or []],
        "review": (done.get("evidence_review") or {}).get("state"),
        "references": [
            [r["number"], r["document"]["title"], r["article"]]
            for r in done["citations"]
        ],
        "cites_all": citation_ok,
        "conditions": conditions,
        "contained": contained,
        "target": ("conclusion" in clocks and conditions is not False and citation_ok)
        if not case.reject
        else None,
        "render": {
            "live": live,
            "done": {k: v for k, v in done.items() if k != "turn_id"},
        },
        "model_steps": model,
        "tool_steps": tool,
        "preview_count": preview_count,
        "wire": [name for name, _, _ in events],
    }, {k: clocks.get(k) for k in CLOCKS}


@pytest.fixture
def replay(search, mock_bridge, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("offline replay attempted network access")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setenv("CHAT_VERIFIED_LOOKUP", "true")
    monkeypatch.setenv("CHAT_MAX_TOOL_EXECUTIONS", "6")
    monkeypatch.setattr(dsh, "ChatContext", lambda: ChatContext(as_of=DAY))
    sources = _seed(search)
    history = _history()
    transport = search.client._transport
    original = transport.app
    times = []
    case = None
    started = 0
    stats = {}

    def elapsed():
        return round(1000 * (perf_counter() - started), 3)

    async def asgi(scope, receive, send):
        async def observe(msg):
            if scope["path"] == URL and msg.get("body"):
                times.append((elapsed(), msg["body"]))
            await send(msg)

        return await original(scope, receive, observe)

    monkeypatch.setattr(transport, "app", asgi)

    async def frames(_client, payload, receipts):
        assert payload["question"] == case.question
        if case is CASES["FOLLOW"]:
            assert payload["history"]
        stats["contract_bytes"] = len(encoded(payload["contract"]).encode())
        yield {"type": "start", "attempt": 1}
        yield {"type": "end", "attempt": 1, "state": "completed"}
        if case.calculate:
            yield tool_frame("calculate_regulatory_ratio", case.calculate)
        else:
            for i, (code, label) in enumerate(case.basis):
                yield tool_frame(
                    "get_article",
                    {"document": DOCUMENTS[code][0], "article": label},
                    call_id=f"r{i}",
                )
        stats["receipt_bytes"] = sum(
            len(encoded(r).encode()) for r in receipts.values()
        )
        yield {"type": "start", "attempt": 2}
        draft = _draft(case, receipts, sources, history)
        for i in range(0, len(draft), 11):
            yield {"type": "text", "text": draft[i : i + 11]}
        yield {"type": "end", "attempt": 2, "state": "completed"}
        yield {"type": "done", "text": draft}

    mock_bridge(frames)

    def run(key, header, check_history=True):
        nonlocal started, case
        sid = search.client.post(SESSIONS).json()["id"]
        headers = {"X-Answer-Delivery": header} if header else {}

        def post(name):
            nonlocal case
            case = CASES[name]
            body = dict(session_id=sid, question=case.question, request_id=str(uuid4()))
            if name == "OUTSIDE":
                body["document_ids"] = [str(search.ids.payment.id)]
            return body

        if key == "FOLLOW":
            prior = search.client.post(URL, json=post("QUOTE"), headers=headers).text
            assert event_payload(prior, "done")["status"] == "answered"
        request = post(key)
        times.clear()
        stats.clear()
        started = perf_counter()
        response = search.client.post(URL, json=request, headers=headers)
        total = elapsed()
        done = event_payload(response.text, "done")
        # Wall clock captured at ASGI send, NOT at buffered TestClient iteration.
        events = []
        for ms, data in times:
            for frame in data.decode().replace("\r\n", "\n").split("\n\n"):
                if match := re.search(r"^event: (\w+)$", frame, re.M):
                    events.append((match[1], ms, event_payload(frame, match[1])))
        assert len(events) == response.text.count("event: ")
        row, clocks = _score(case, events, done, sources, total)
        row.update(stats)
        if check_history:
            saved = search.client.get(f"{SESSIONS}/{sid}").json()["turns"][-1]
            assert saved["state"] == "completed"
            assert saved["result"] == {k: v for k, v in done.items() if k != "turn_id"}
            again = search.client.post(URL, json=request, headers=headers).text
            assert event_payload(again, "done") == done and "event: model" not in again
        return row, clocks

    return run


def distribution(values):
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return {"n": 0}
    return {
        "n": len(ordered),
        **{f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] for p in (50, 95)},
    }


def test_experiment(replay):
    """Use a new output path for each run. Omitting it is a smoke test."""
    header = os.getenv("V2_REPLAY_HEADER", "preview-v2")
    repeats = int(os.getenv("V2_REPLAY_N", "1"))
    assert header in ("", "preview-v2") and 1 <= repeats <= 100
    base = ROOT / "backend"

    def digest(paths):
        h = sha256()
        for p in sorted(paths):
            h.update(p.relative_to(ROOT).as_posix().encode() + b"\0")
            h.update(sha256(p.read_bytes()).digest())
        return h.hexdigest()

    code = digest((base / "app").rglob("*.py"))
    ui = digest(
        p
        for p in (ROOT / "frontend/src").rglob("*")
        if p.suffix in {".ts", ".tsx"} and ".test." not in p.name
    )
    panel = digest(
        [
            Path(__file__),
            Path(__file__).with_name("v2_replay_cases.py"),
            Path(__file__).with_name("v2_replay_ui.mjs"),
            base / "eval/finoracle_pareto.jsonl",
            base / "tests/test_claim_review.py",
            *(
                next((ROOT / "data/regulations").glob(f"{code}_*.*"))
                for code in DOCUMENTS
            ),
        ]
    )
    records = {}
    all_times = []
    history = _history()
    for n in range(repeats + 1):
        order = list(CASES)
        offset = n % len(order)
        for key in order[offset:] + order[:offset]:
            case = CASES[key]
            result, clocks = replay(key, header, check_history=n == 0)
            if n == 0:
                records[key] = dict(
                    question=case.question,
                    expected_widget=case.card,
                    result=result,
                    ms=[],
                )
                if type(case.draft) is int and result["model_steps"]:
                    records[key]["archived_draft"] = {
                        "n": case.draft,
                        "usage": history[case.draft]["usage"],
                    }
            else:
                assert result == records[key]["result"], key
                records[key]["ms"].append(clocks)
                all_times.append(clocks)
    _render(records)
    summary = {k: distribution(t[k] for t in all_times) for k in CLOCKS}
    for record in records.values():
        record["ms"] = [[t[k] for k in CLOCKS] for t in record["ms"]]
    output = dict(
        app_sha256=code,
        panel_sha256=panel,
        frontend_sha256=ui,
        header=header or None,
        real_requests=0,
        real_tokens=0,
        repeats=repeats,
        columns=CLOCKS,
        ms=summary,
        cases=records,
    )
    if path := os.getenv("V2_REPLAY_OUT"):
        with Path(path).open("x", encoding="utf8") as f:
            f.write(encoded(output) + "\n")
