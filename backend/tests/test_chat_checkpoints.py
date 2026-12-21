"""Fault injection at the paragraph commit boundary; no provider or server."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.models.chat_session import ChatSession, ChatSessionEvent
from app.services import chat_sessions
from tests.test_chat_api import SESSIONS, URL, event_payload, event_payloads, tool_frame
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search


@pytest.fixture
def two_sources(search, mock_bridge):
    async def frames(_client, _payload, results):
        clauses = []
        for label in ("第一条", "第六条"):
            yield tool_frame(
                "get_article",
                {"document": "证券公司风险处置条例", "article": label},
                call_id=label,
            )
            source = results[label]["evidence"][0]
            clauses.append(f"{source['content']}[[{source['id']}]]")
        yield {"type": "done", "text": "\n\n".join(clauses)}

    mock_bridge(frames)
    sid = search.client.post(SESSIONS).json()["id"]
    req = dict(
        question="请分别列出第一条和第六条。", session_id=sid, request_id=str(uuid4())
    )
    # A previous answer in this session must never become the new turn's prefix.
    first = search.client.post(URL, json={**req, "request_id": str(uuid4())}).text
    assert len(list(event_payloads(first, "paragraph"))) == 2
    assert len(event_payload(first, "done")["citations"]) == 2
    return req


@pytest.mark.parametrize("fail_at", [1, 2])
@pytest.mark.parametrize("failure", ["false", "before_commit", "after_commit"])
def test_failed_turn_only_restores_its_own_durable_prefix(
    search, two_sources, monkeypatch, fail_at, failure
):
    checkpoint = chat_sessions.checkpoint_turn
    calls = 0

    async def injected(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls != fail_at:
            return await checkpoint(*args, **kwargs)
        if failure == "false":
            return False
        if failure == "after_commit":
            assert await checkpoint(*args, **kwargs)
        raise SQLAlchemyError("simulated loss of database connection")

    monkeypatch.setattr(chat_sessions, "checkpoint_turn", injected)
    wire = search.client.post(
        URL, json=two_sources, headers={"X-Answer-Delivery": "checkpointed"}
    ).text
    assert "event: done" not in wire and calls == fail_at
    expected = "CHAT_TURN_EXPIRED" if failure == "false" else "CHAT_UNAVAILABLE"
    assert event_payload(wire, "error")["code"] == expected
    sent = list(event_payloads(wire, "paragraph"))
    assert len(sent) == fail_at - 1
    sid = two_sources["session_id"]
    history = search.client.get(f"{SESSIONS}/{sid}").json()["turns"]
    assert len(history) == 2 and history[0]["state"] == "completed"
    turn = history[-1]
    assert turn["state"] == "failed"
    with search.db() as db:
        events = (
            db.query(ChatSessionEvent)
            .filter_by(session_id=UUID(sid), turn_id=UUID(turn["id"]))
            .order_by(ChatSessionEvent.seq)
            .all()
        )
        count = fail_at - 1 + int(failure == "after_commit")
        assert [e.kind for e in events] == [
            "question",
            *(["paragraph"] * count),
            "failed",
        ]
        durable = events[-2].payload["result"] if count else None
        assert turn["result"] == events[-1].payload["result"] == durable
        if count:
            assert durable["status"] == "partial"
            assert [c["article"] for c in durable["citations"]] == ["第一条", "第六条"][
                :count
            ]
            assert ("专项检查" in durable["answer"]) == (count == 2)
    retry = search.client.post(URL, json=two_sources).text
    assert event_payload(retry, "error")["code"] == "CHAT_TURN_ALREADY_SETTLED"
    assert calls == fail_at


def test_cleanup_cannot_overwrite_a_new_owner_of_the_lease(
    search, two_sources, monkeypatch
):
    checkpoint = chat_sessions.checkpoint_turn
    sid = UUID(two_sources["session_id"])
    successor = uuid4()

    async def lose_lease(session, turn, result, execution):
        if len(result.citations) == 2:
            with search.db() as db:
                db.get(ChatSession, sid).active_turn_id = successor
                db.commit()
        return await checkpoint(session, turn, result, execution)

    monkeypatch.setattr(chat_sessions, "checkpoint_turn", lose_lease)
    wire = search.client.post(URL, json=two_sources).text
    assert event_payload(wire, "error")["code"] == "CHAT_TURN_EXPIRED"
    (sent,) = event_payloads(wire, "paragraph")
    with search.db() as db:
        assert db.get(ChatSession, sid).active_turn_id == successor
    turn = search.client.get(f"{SESSIONS}/{sid}").json()["turns"][-1]
    assert turn["state"] == "interrupted"
    assert turn["result"]["answer"] == sent["text"]
    assert turn["result"]["citations"] == sent["citations"]
