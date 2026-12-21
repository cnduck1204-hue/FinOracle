"""Faults *after* a confirmed paragraph but on either side of terminal commit.

Use pytest explicitly. A local in-memory test bridge rejects all model traffic.
"""

from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

import tests.conftest  # noqa: F401
from app.models import DocumentChunk
from app.models.document import content_digest
from app.services import chat_sessions
from tests.test_chat_api import SESSIONS, URL, event_payload, event_payloads
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import mock_dsh as mock_dsh
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search
from tests.test_verified_lookup import published as published

QUESTION = "《证券公司风险处置条例》第六条原文"
HEADERS = {"X-Answer-Delivery": "preview-v2"}


@pytest.mark.parametrize("committed", [False, True])
def test_durable_history_not_predicted_by_paragraph(published, monkeypatch, committed):
    client = published.client
    sid = client.post(SESSIONS).json()["id"]
    payload = dict(session_id=sid, question=QUESTION, request_id=str(uuid4()))
    finish = chat_sessions.finish_turn

    async def drop_ack(session, turn, state, result, **kwargs):
        if state != "completed" or committed:
            saved = await finish(session, turn, state, result, **kwargs)
            if state != "completed":
                return saved
            assert saved
        raise SQLAlchemyError("simulated terminal write or acknowledgement loss")

    monkeypatch.setattr(chat_sessions, "finish_turn", drop_ack)
    wire = client.post(URL, json=payload, headers=HEADERS).text
    assert "event: done" not in wire and "event: model" not in wire
    assert event_payload(wire, "error")["code"] == "CHAT_UNAVAILABLE"
    (frame,) = event_payloads(wire, "paragraph")
    assert frame["status"] == "answered" and frame["checks"][0]["state"] == "verified"
    (turn,) = client.get(f"{SESSIONS}/{sid}").json()["turns"]
    assert turn["state"] == ("completed" if committed else "failed")
    history = turn["result"]
    assert history["answer"] == frame["text"]
    assert history["citations"] == frame["citations"]
    retry = client.post(URL, json=payload, headers=HEADERS).text
    assert all(
        f"event: {event}" not in retry for event in ("paragraph", "model", "tool")
    )
    if committed:
        assert history["status"] == "answered" and history["checks"] == frame["checks"]
        assert event_payload(retry, "done") == {**history, "turn_id": turn["id"]}
    else:
        assert history["status"] == "partial" and not history.get("checks")
        assert event_payload(retry, "error")["code"] == "CHAT_TURN_ALREADY_SETTLED"


@pytest.mark.parametrize(
    "header", ["checkpointed", "preview-v1", "preview-v2, checkpointed"]
)
def test_no_early_verdict_for_unnegotiated_client(published, header):
    wire = published.client.post(
        URL, json={"question": QUESTION}, headers={"X-Answer-Delivery": header}
    ).text
    paragraph = event_payload(wire, "paragraph")
    assert not {"status", "checks", "as_of", "evidence_review"} & paragraph.keys()
    assert event_payload(wire, "done")["checks"][0]["state"] == "verified"


def test_no_early_verdict_outside_document_scope(published):
    payload = {"question": QUESTION, "document_ids": [str(published.ids.payment.id)]}
    wire = published.client.post(URL, json=payload, headers=HEADERS).text
    assert "event: paragraph" not in wire
    assert "event: answer_delta" not in wire and "event: model" not in wire
    assert event_payload(wire, "done")["status"] == "insufficient_evidence"


@pytest.mark.parametrize("heading", ["第七条", "第17条", "第六条之一"])
def test_no_early_verdict_on_mislabeled_body(published, heading):
    # The lookup and terminal reload agree with each other but not with the
    # visible heading. A metadata-only check must not endorse the wrong quote.
    with published.db() as db:
        row = db.get(DocumentChunk, published.ids.current_chunks[1])
        assert row.article == "第六条"
        row.content = f"{heading} 本条另有例外。"
        row.content_sha256 = content_digest(row.content)
        db.commit()
    payload = {"question": "《证券公司风险处置条例》第一条及第六条原文"}
    wire = published.client.post(URL, json=payload, headers=HEADERS).text
    assert "event: paragraph" not in wire
    done = event_payload(wire, "done")
    assert done["status"] == "insufficient_evidence"
    assert not done.get("verified") and not done.get("checks")
