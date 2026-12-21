"""Opt-in local ASGI experiment. Default is offline and cannot issue network calls.

The bridge is replaced by an instrumented fixed-contract driver. Only the public
panel goes to the provider, never session metadata, credentials, or live data.
"""

import asyncio
import hashlib
import os
import re
from datetime import date
from time import perf_counter
from uuid import UUID, uuid4

import httpx
import pytest

import tests.conftest  # noqa: F401
from app.agent import verified_lookup as lookup
from app.agent.articles import ArticleArguments
from app.core.config import GraphLlmSettings
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.chat_session import ChatSessionEvent
from app.models.document import content_digest
from eval.study_live import BOOK, compact, stream
from eval.study_panel import BANK, MIN, fixture, payload
from eval.study_perf_variants import compose_quote, narrow_request
from tests.test_chat_api import SESSIONS, URL, event_payload, event_payloads, tool_frame
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search

FIXED_PLAN = "\n本轮实验仅开放单条原文精查。只调用一次 get_article，document 填制度全名（不带书名号），article 填完整条号；不要申请相邻条文，不指定起始位置。"


def allowed(proposed):
    if list(proposed) != [0] or proposed[0][0] != "get_article":
        return False
    try:
        args = ArticleArguments.model_validate_json(proposed[0][1])
    except ValueError:
        return False
    return args == ArticleArguments(document=BANK, article="第二十六条")


def test_compare(search, mock_bridge, monkeypatch, tmp_path):
    real = os.getenv("FIN_STUDY_JOINT")
    if real and real not in ("pilot", "series"):
        pytest.fail("invalid batch")
    report = BOOK.parent / f"joint-{real}.jsonl" if real else tmp_path / "mock.jsonl"
    if real:
        settings = GraphLlmSettings()
        if not settings.deepseek_api_key or settings.chat_base_url not in (
            "https://api.deepseek.com",
            "https://api.deepseek.com/v1",
        ):
            pytest.fail("configured official endpoint required")
    # Actual application SQL, publications, delivery, checkpoints, and session reads.
    _, (ref,), _, _ = fixture("MIN")
    with search.db() as db:
        doc = db.get(Document, search.ids.securities.id)
        doc.title = BANK
        doc.issuer = "国家金融监督管理总局"
        version = db.get(DocumentVersion, search.ids.current.id)
        version.validity_status = "effective"
        version.published_date = date(2023, 10, 26)
        version.source_url = (
            "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1134197"
        )
        version.effective_date = date(2024, 1, 1)
        version.version_note = "2023年发布"
        version.document_number = "国家金融监督管理总局令2023年第4号"
        db.query(DocumentChunk).filter_by(version_id=version.id).delete()
        db.add(
            DocumentChunk(
                id=321,
                document_id=doc.id,
                version_id=version.id,
                ordinal=1,
                article=ref.article,
                chapter="",
                content=ref.content,
                content_sha256=content_digest(ref.content),
                sources=["text"],
            )
        )
        db.commit()
    transport = search.client._transport
    original = transport.app

    async def observe(scope, receive, send):
        async def send_at(msg):
            if scope["path"] == URL:
                for name in re.findall(rb"(?m)^event: (\w+)", msg.get("body", b"")):
                    row["sse"].append(
                        [name.decode(), round((perf_counter() - t) * 1000, 2)]
                    )
            await send(msg)

        return await original(scope, receive, send_at)

    monkeypatch.setattr(transport, "app", observe)

    def request(attempt, plan):
        # Both generation arms see the *same* normalized tool receipt. The bridge
        # checks it against the scoped result, then remaps the opaque alias locally.
        data = payload("MIN", "A")
        if plan:
            data["messages"] = data["messages"][:2]
            if real != "pilot":
                data["messages"][0]["content"] += FIXED_PLAN
        if not real:
            return (
                {
                    "text": ref.content + "[[e0000000000000001]]",
                    "usage": {},
                    "finish_reason": "tool_calls" if plan else "stop",
                },
                {0: ["get_article", compact(dict(document=BANK, article=ref.article))]},
            )
        body = compact(dict(data, model=settings.chat_model)).encode()
        meta = dict(
            phase="latency" if real == "pilot" else "joint",
            experiment=f"{real}:{rep}:{arm}:{attempt}",
            question="MIN",
            arm=arm,
            model=settings.chat_model,
            purpose="plan" if plan else "after get_article",
            round=attempt,
            retry=bool(real == "series" and arm == "R" and rep == 0 and plan),
            payload_sha256=hashlib.sha256(body).hexdigest(),
        )
        with httpx.Client(timeout=25, follow_redirects=False) as client:
            return stream(
                client,
                settings.chat_base_url + "/chat/completions",
                settings.deepseek_api_key.get_secret_value(),
                body,
                meta,
            )

    async def bridge(client, private, receipts):
        assert (
            arm in ("R", "F") and private["question"] == MIN and not private["history"]
        )
        count = 0
        if arm == "R":
            count = 1
            yield dict(type="start", attempt=count)
            result, proposal = await asyncio.to_thread(request, count, True)
            yield dict(
                type="end", state="completed", attempt=count, usage=result["usage"]
            )
            if result["finish_reason"] != "tool_calls" or not allowed(proposal):
                row["failure"] = "outside frozen plan"
                row["tool_count"] = len(proposal)
                yield dict(type="error")
                return
        yield tool_frame(
            "get_article", dict(document=BANK, article=ref.article), call_id="fixed"
        )
        (source,) = receipts["fixed"]["evidence"]
        assert (
            source["content"] == ref.content
            and source["article"] == ref.article
            and source["document"] == BANK
            and source["version"] == "2023年发布"
            and source["validity_status"] == "effective"
            and not source["truncated"]
            and source["effective_date"] == "2024-01-01"
        )
        count += 1
        yield dict(type="start", attempt=count)
        result, _ = await asyncio.to_thread(request, count, False)
        yield dict(type="end", state="completed", attempt=count, usage=result["usage"])
        if result["finish_reason"] != "stop" or not result["text"].strip():
            row["failure"] = "not final"
            yield dict(type="error")
            return
        text = result["text"].replace(
            "[[e0000000000000001]]", "[[" + source["id"] + "]]"
        )
        yield dict(type="done", text=text)

    mock_bridge(bridge)
    orders = ["RFQ"] if real != "series" else ["RFQ", "QFR", "FQR", "RQF", "QRF", "FRQ"]
    with report.open("x", encoding="utf8") as log:
        for rep, order in enumerate(orders):
            for arm in order:
                row = dict(arm=arm, rep=rep, sse=[])
                sid = search.client.post(SESSIONS).json()["id"]
                req = dict(session_id=sid, question=MIN, request_id=str(uuid4()))
                with monkeypatch.context() as v:
                    if arm == "Q":
                        v.setattr(lookup, "exact_request", narrow_request)
                        v.setattr(lookup, "_compose", compose_quote)
                    t = perf_counter()
                    wire = search.client.post(
                        URL, json=req, headers={"X-Answer-Delivery": "checkpointed"}
                    ).text
                    row["total_ms"] = round((perf_counter() - t) * 1000, 2)
                done = next(event_payloads(wire, "done"), None)
                if not done:
                    row["error"] = event_payload(wire, "error")["code"]
                    print(compact(row), file=log, flush=True)
                    pytest.fail("stopped after failed case")
                row.update(
                    answer=done["answer"],
                    state=done["status"],
                    review=done.get("evidence_review"),
                    metrics=done.get("verified", {}).get("metrics"),
                    checks=done.get("checks"),
                    citations=[x["article"] for x in done["citations"]],
                )
                turn = event_payload(wire, "turn")
                with search.db() as db:
                    trace = (
                        db.query(ChatSessionEvent)
                        .filter_by(turn_id=UUID(turn["turn_id"]), kind="completed")
                        .one()
                        .payload["trace"]
                    )
                    row.update(
                        api=trace["api_ms"],
                        models=[m["elapsed_ms"] for m in trace["models"]],
                        tools=[m["elapsed_ms"] for m in trace["tools"]],
                    )
                stored = search.client.get(f"{SESSIONS}/{sid}").json()["turns"][-1][
                    "result"
                ]
                row["restored"] = all(
                    stored.get(k) == done.get(k)
                    for k in ("answer", "citations", "checks", "verified")
                )
                print(compact(row), file=log, flush=True)
                assert row["restored"] and not list(
                    event_payloads(wire, "answer_delta")
                )
                assert (
                    len(row["models"]) == {"R": 2, "F": 1, "Q": 0}[arm]
                    and len(row["tools"]) == 1
                )
                if arm == "Q":
                    assert [m[1] for m in row["metrics"]] == ["≥5%", "≥6%", "≥8%"]
                    assert row["checks"][0]["state"] == "verified"
