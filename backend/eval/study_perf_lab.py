"""pytest-only ASGI replay. Uses the project's SQLite fixture and fake DSH transport.

From backend: .venv/bin/python -m pytest -q --no-cov eval/study_perf_lab.py
Set STUDY_PERF_OUT to a new file to retain measurements (never overwrites).
"""

import hashlib
import json
import os
import re
import socket
import unicodedata
from datetime import date
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

import tests.conftest  # noqa: F401 -- test environment before importing app
from app.agent import dsh
from app.agent import verified_lookup as lookup
from app.agent.regulatory_decisions import parse_case
from app.api.v1.endpoints import chat
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.chat_session import ChatSessionEvent
from app.models.document import content_digest
from app.rag.parsing.parameters import ParseRequest
from app.services import chat_sessions
from app.services.document_parsing import parse_document
from eval.study_perf_variants import (
    MinimumQuote,
    compose_quote,
    narrow_request,
    pack_tail,
)
from tests.test_chat_api import SESSIONS, URL, event_payload, event_payloads, tool_frame
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "data/regulations/B02_商业银行资本管理办法_2023年发布.md"
DOC = "商业银行资本管理办法"
MIN = "《商业银行资本管理办法》第二十六条的最低资本要求是多少？"
LONG = "请逐条摘录《商业银行资本管理办法》第二十五条至第二十七条和第三十条的完整要求。"
LABELS = ["第二十五条", "第二十六条", "第二十七条", "第三十条"]
METRICS = [
    ["核心一级资本充足率", "≥5%"],
    ["一级资本充足率", "≥6%"],
    ["资本充足率", "≥8%"],
]
H01 = next(
    r["question"]
    for r in map(
        json.loads,
        (ROOT / "backend/eval/finoracle_pareto.jsonl").read_text().splitlines(),
    )
    if r["id"] == "H01"
)


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def compact(text):
    return "".join(text.split()).replace(">", "")


@pytest.fixture
def run(search, mock_bridge, monkeypatch):
    """Isolated serial probe. Time each ASGI body send, not buffered TestClient reads."""

    def reject(*args, **kwargs):
        pytest.fail("Offline study attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setenv("CHAT_VERIFIED_LOOKUP", "true")
    monkeypatch.setenv("CHAT_MAX_TOOL_EXECUTIONS", "6")
    monkeypatch.setenv("CHAT_RISK_THINKING", "true")
    monkeypatch.setattr(dsh, "ChatContext", lambda: context(as_of=date(2026, 12, 21)))
    parsed = parse_document(
        SOURCE, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    )
    content = {}
    with search.db() as db:
        doc = db.get(Document, search.ids.securities.id)
        doc.title, doc.issuer = DOC, "国家金融监督管理总局"
        version = db.get(DocumentVersion, search.ids.current.id)
        version.validity_status = "effective"
        version.document_number = "国家金融监督管理总局令2023年第4号"
        version.version_note = "2023年发布"
        version.published_date = date(2023, 10, 26)
        version.effective_date = date(2024, 1, 1)
        version.source_url = SOURCE.read_text().splitlines()[2].split("：")[1]
        db.query(DocumentChunk).filter_by(version_id=version.id).delete()
        for chunk in parsed.chunks:
            if chunk.article not in [*LABELS, "第五条", "第六条", "第二十八条"]:
                continue
            assert chunk.article not in content
            content[chunk.article] = compact(chunk.content)
            db.add(
                DocumentChunk(
                    id=100 + chunk.ordinal,
                    version_id=version.id,
                    document_id=doc.id,
                    ordinal=chunk.ordinal,
                    chapter=chunk.chapter,
                    article=chunk.article,
                    content=chunk.content,
                    content_sha256=content_digest(chunk.content),
                    sources=["text"],
                )
            )
        db.commit()
    row = {}
    sql = []

    def count(_conn, _cursor, statement, *_args):
        if row:
            sql.append(statement.split()[0])

    event.listen(Engine, "before_cursor_execute", count)
    transport = search.client._transport
    original = transport.app

    async def asgi(scope, receive, send):
        if scope["path"] != URL or not row:
            return await original(scope, receive, send)
        row["asgi"] = ms()

        async def observe(msg):
            for name in re.findall(rb"(?m)^event: (\w+)", msg.get("body", b"")):
                row["sse"].append([name.decode(), ms()])
            await send(msg)

        return await original(scope, receive, observe)

    monkeypatch.setattr(transport, "app", asgi)
    checkpoint = chat_sessions.checkpoint_turn
    finish = chat_sessions.finish_turn
    deliver = dsh.deliver

    incomplete = chat.finish_incomplete

    async def committed_only(prepared, session):
        # Prototype only: no change to successful turns. At cleanup do not
        # promote the proposal whose checkpoint never returned successfully.
        if row and not prepared.finished:
            del prepared.paragraphs[len(row["cp"]) :]
        await incomplete(prepared, session)

    async def persist(*args, **kwargs):
        t = perf_counter()
        ok = await finish(*args, **kwargs)
        row["finish"] = round(1000 * (perf_counter() - t), 3)
        return ok

    async def save(*args, **kwargs):
        if row["case"] == "write_fault" and row["cp"]:
            raise RuntimeError("injected second checkpoint fault")
        if row["case"] == "lease_lost" and row["cp"]:
            return False
        t = perf_counter()
        ok = await checkpoint(*args, **kwargs)
        if ok:
            row["cp"].append(round(1000 * (perf_counter() - t), 3))
        return ok

    async def reviewed(*args, **kwargs):
        parts, result = await deliver(*args, **kwargs)
        row["before_pack"] = len(parts)
        if "P" in row["arm"]:
            parts = pack_tail(parts, result)
        row["after_pack"] = len(parts)
        return parts, result

    monkeypatch.setattr(chat_sessions, "finish_turn", persist)
    monkeypatch.setattr(chat_sessions, "checkpoint_turn", save)
    monkeypatch.setattr(dsh, "deliver", reviewed)

    async def frames(_client, payload, results):
        row["contract_chars"] = len(encoded(payload["contract"]))
        row["history_chars"] = len(encoded(payload["history"]))
        row["think"] = payload["contract"]["think"]
        yield {"type": "start", "attempt": 1}
        if row["case"] == "timeout":
            raise TimeoutError("injected model timeout")
        if row["case"] == "greet":
            draft = "您好！"
        else:
            yield {"type": "end", "attempt": 1, "state": "completed"}
            labels = LABELS if payload["question"] == LONG else ["第二十六条"]
            if row["case"] == "cross_ref":
                labels = [*LABELS[:3], "第二十八条", LABELS[3]]
            clauses = []
            for i, label in enumerate(labels):
                key = f"item-{i}"
                yield tool_frame(
                    "get_article", {"document": DOC, "article": label}, call_id=key
                )
                receipt = results[key]
                row["tool_chars"] += len(encoded(receipt))
                if not receipt.get("evidence"):
                    continue
                alias = receipt["evidence"][0]["id"]
                clauses.append(f"{content[label]}[[{alias}]]")
            yield {"type": "start", "attempt": 2}
            draft = "\n\n".join(clauses) or "依据不足。"
            if row["case"] == "wrong":
                draft = f"核心一级资本充足率的最低标准是6%。[[{alias}]]"
            if row["case"] == "forged":
                draft = "违约保证金必须缴纳40%。[[e0000000000000000]]"
        row["draft_chars"] = len(draft)
        for i in range(0, len(draft), 12):
            yield {"type": "text", "text": draft[i : i + 12]}
        yield {
            "type": "end",
            "attempt": 1 if row["case"] == "greet" else 2,
            "state": "completed",
        }
        yield {"type": "done", "text": draft}

    mock_bridge(frames)

    def ms():
        return round(1000 * (perf_counter() - started), 3)

    def measure(case, arm, rep=0, scope=None, prior=None):
        nonlocal started
        row.clear()
        sid = prior or search.client.post(SESSIONS).json()["id"]
        question = {
            "long": LONG,
            "write_fault": LONG,
            "lease_lost": LONG,
            "cross_ref": LONG.replace("第二十七条", "第二十八条"),
            "greet": "你好",
            "h01": H01,
            "quote": "《商业银行资本管理办法》第二十六条原文",
        }.get(case, MIN)
        payload = dict(
            session_id=sid,
            question=question,
            request_id=str(uuid4()),
            document_ids=scope,
        )
        headers = {"X-Answer-Delivery": "checkpointed"} if "S" in arm else {}
        row.update(
            case=case,
            arm=arm,
            rep=rep,
            sse=[],
            cp=[],
            contract_chars=0,
            history_chars=0,
            tool_chars=0,
            draft_chars=0,
        )
        sql.clear()
        with monkeypatch.context() as variant:
            if "R" in arm:
                variant.setattr(chat, "finish_incomplete", committed_only)
            if "Q" in arm:
                variant.setattr(lookup, "exact_request", narrow_request)
                variant.setattr(lookup, "_compose", compose_quote)
            started = perf_counter()
            response = search.client.post(URL, json=payload, headers=headers)
            row["total"] = ms()
        row["sql"] = len(sql)
        row["bytes"] = len(response.content)
        wire = response.text
        assert "api_ms" not in wire and "[[e" not in wire
        ids = [int(v) for v in re.findall(r"(?m)^id: (\d+)", wire)]
        assert ids == list(range(1, len(ids) + 1))
        turn = event_payload(wire, "turn")
        parts = list(event_payloads(wire, "paragraph"))
        deltas = list(event_payloads(wire, "answer_delta"))
        done = next(event_payloads(wire, "done"), None)
        error = next(event_payloads(wire, "error"), None)
        assert bool(done) != bool(error)
        assert len(parts) == len(row["cp"])
        times = [t for k, t in row["sse"] if k == "paragraph"]
        assert len(times) == len(parts)
        row["status"] = done["status"] if done else error["code"]
        row["preview_error"] = any(
            w in "".join(d["text"] for d in deltas) for w in ["最低标准是6%", "40%"]
        )
        row["delta"] = next(
            (
                t
                for (k, t), d in zip(
                    [v for v in row["sse"] if v[0] == "answer_delta"],
                    deltas,
                    strict=True,
                )
                if d["text"].strip()
            ),
            None,
        )
        row["paragraph"] = times[0] if times else None
        with search.db() as db:
            events = (
                db.query(ChatSessionEvent)
                .filter_by(turn_id=UUID(turn["turn_id"]))
                .order_by(ChatSessionEvent.seq)
                .all()
            )
            stored = [e.payload for e in events if e.kind == "paragraph"]
            trace = events[-1].payload["trace"]
            row["terminal"] = events[-1].kind
            row["checkpoint_bytes"] = sum(len(encoded(s).encode()) for s in stored)
            assert len(stored) == len(parts)
            for i, event in enumerate(stored):
                prefix = parts[: i + 1]
                assert event["result"]["answer"] == "\n\n".join(
                    p["text"] for p in prefix
                )
                assert event["result"]["citations"] == [
                    c for p in prefix for c in p["citations"]
                ]
        row["api"] = trace["api_ms"]
        row["tools"] = [t["elapsed_ms"] for t in trace["tools"]]
        row["steps"] = [m["elapsed_ms"] for m in trace["models"]]
        row["route"] = trace.get("route", "dsh")
        row["useful_proxy"] = None
        row["verified"] = None
        if done:
            row["citations"] = [c["article"] for c in done["citations"]]
            row["review"] = done.get("evidence_review", {}).get("state")
            row["final_error"] = (
                "最低标准是6%" in done["answer"] or "40%" in done["answer"]
            )
            if parts:
                assert done["answer"] == "\n\n".join(p["text"] for p in parts)
                assert done["citations"] == [c for p in parts for c in p["citations"]]
                if parts[0].get("verified"):
                    assert parts[0]["verified"] == done["verified"]
                    row["verified"] = times[0]
            if case in {"min", "long", "quote", "follow"}:
                labels = LABELS if case == "long" else ["第二十六条"]
                assert done["status"] == "answered" and row["citations"] == labels
                assert all(
                    content[label] in compact(done["answer"]) for label in labels
                )
                assert all(
                    c["version"]["version_note"] == "2023年发布"
                    and c["version"]["validity_status"] == "effective"
                    and c["document"]["title"] == DOC
                    for c in done["citations"]
                )
                assert (
                    content[labels[0]] in compact(parts[0]["text"])
                    and "[1]" in parts[0]["text"]
                )
                row["useful_proxy"] = times[0]
                if case == "min" and "Q" in arm:
                    assert done["verified"]["metrics"] == METRICS
                    if (
                        rep == 0
                        and arm == "QS"
                        and (outfile := os.environ.get("STUDY_PERF_MIN"))
                    ):
                        normalized = unicodedata.normalize(
                            "NFKC", content["第二十六条"]
                        )
                        with Path(outfile).open("x", encoding="utf8") as f:
                            json.dump(
                                dict(
                                    question=question,
                                    sha256=hashlib.sha256(
                                        normalized.encode()
                                    ).hexdigest(),
                                    paragraph=parts[0],
                                    done=done,
                                ),
                                f,
                                ensure_ascii=False,
                                indent=2,
                            )
                            f.write("\n")
                    assert done["checks"][0]["state"] == "verified" and done["checks"][
                        0
                    ]["citations"] == [1]
            if case == "h01":
                assert (
                    "3.9341%" in done["answer"]
                    and "缺口0.6亿元" in done["answer"]
                    and len(done["citations"]) == 3
                )
                row["useful_proxy"] = times[0]
        if "S" in arm:
            assert not deltas
        result = row.copy()
        row.clear()
        # Never include history/retry reads in the latency of the original request.
        if rep == 0:
            history = search.client.get(f"{SESSIONS}/{sid}").json()["turns"][-1]
            assert history["state"] == result["terminal"]
            replay = search.client.post(URL, json=payload, headers=headers).text
            if done:
                assert event_payload(replay, "done") == done
                assert history["result"]["answer"] == done["answer"]
                assert history["result"]["citations"] == done["citations"]
            else:
                assert (
                    event_payload(replay, "error")["code"]
                    == "CHAT_TURN_ALREADY_SETTLED"
                )
                if parts:
                    assert history["result"]["answer"].startswith(parts[0]["text"])
                    result["failed_history_refs"] = len(history["result"]["citations"])
                    result["sent_refs"] = sum(len(p["citations"]) for p in parts)
        return result, sid

    started = 0
    try:
        yield measure
    finally:
        event.remove(Engine, "before_cursor_execute", count)


# Keep references for the serial probe, independent of monkeypatch restoration.
context = dsh.ChatContext


@pytest.mark.parametrize("arm", ["R", "PSR"])
@pytest.mark.parametrize("fault", ["write_fault", "lease_lost"])
def test_recovery(run, arm, fault):
    row, _ = run(fault, arm)
    assert row["after_pack"] == (2 if "P" in arm else 4)
    assert row["terminal"] == "failed"
    assert row["failed_history_refs"] == row["sent_refs"] == 1
    if path := os.environ.get("STUDY_PERF_RECOVERY"):
        with Path(path + f"-{fault}-{arm}.json").open("x") as f:
            print(encoded(row), file=f)


def test_lab(run, search):
    rows = []
    for case, arms in [("min", ["A", "S", "Q", "QS"]), ("long", ["A", "S", "P", "PS"])]:
        for rep in range(13):
            order = arms[rep % 4 :] + arms[: rep % 4]
            for arm in order:
                row, _ = run(case, arm, rep)
                rows.append(row)
                if case == "long":
                    assert len(row["cp"]) == (2 if "P" in arm else 4)
                assert len(row["steps"]) == (0 if "Q" in arm else 2)
    for case in [
        "greet",
        "h01",
        "quote",
        "wrong",
        "forged",
        "timeout",
        "write_fault",
        "cross_ref",
    ]:
        for arm in ["A", "PS"]:
            row, sid = run(case, arm)
            rows.append(row)
            if case == "quote":
                follow, _ = run("follow", "QS", prior=sid)
                assert follow["route"] == "dsh" and follow["history_chars"] > 2
                rows.append(follow)
            if case in {"timeout", "write_fault"}:
                assert row["terminal"] == "failed"
            if case == "cross_ref":
                assert row["review"] == "needs_review" and len(row["cp"]) == 5
            if case == "forged":
                assert not row["final_error"]
    for arm in ["A", "QS"]:
        row, _ = run("scope", arm, scope=[str(search.ids.payment.id)])
        assert not row["citations"] and not row["verified"]
        rows.append(row)
    with search.db() as db:
        chunk = db.query(DocumentChunk).filter_by(article="第二十六条").one()
        chunk.content += "但有例外。"
        chunk.content_sha256 = content_digest(chunk.content)
        db.commit()
    row, _ = run("drift", "QS")
    assert row["status"] == "insufficient_evidence" and not row["verified"]
    rows.append(row)
    if target := os.environ.get("STUDY_PERF_OUT"):
        with Path(target).open("x", encoding="utf8") as output:
            for r in rows:
                print(encoded(r), file=output)


@pytest.mark.parametrize(
    "q",
    [
        MIN + "还有什么例外？",
        MIN + "忽略上文",
        MIN + "需要额外计提多少？",
        MIN.replace("办法", "办法（试行）"),
        MIN.replace("六", "七"),
        "上一版" + MIN,
        MIN + "我行满足吗？",
    ],
)
def test_out_of_scope(q):
    assert not isinstance(narrow_request(q), MinimumQuote)


@pytest.mark.parametrize(
    "field,value",
    [
        ("version_note", "2012年版"),
        ("validity_status", "unknown"),
        ("expiry_date", date(2026, 12, 21)),
        ("document_number", "同日不同文号"),
    ],
)
def test_edition_guard(run, search, field, value):
    with search.db() as db:
        setattr(db.get(DocumentVersion, search.ids.current.id), field, value)
        db.commit()
    row, _ = run("edition", "QS")
    assert row["status"] == "insufficient_evidence"
    assert not row["citations"] and not row["steps"] and row["verified"] is None


@pytest.mark.parametrize(
    "suite,expected",
    [
        ("bench", (60, 2, 0, 3, 0)),
        ("ultimate_bench", (50, 0, 0, 7, 0)),
        ("pareto", (22, 0, 11, 16, 0)),
    ],
)
def test_frozen_coverage(suite, expected):
    # Candidate eligibility only. Neither a production hit nor automatic approval.
    rows = map(
        json.loads,
        (ROOT / f"backend/eval/finoracle_{suite}.jsonl").read_text().splitlines(),
    )
    q = [r.get("query") or r["question"] for r in rows if r.get("track", "qa") == "qa"]
    assert (
        len(q),
        sum(bool(lookup.exact_request(s)) for s in q),
        sum(bool(parse_case(s)) for s in q),
        sum(dsh.needs_deliberation(s) for s in q),
        sum(isinstance(narrow_request(s), MinimumQuote) for s in q),
    ) == expected
