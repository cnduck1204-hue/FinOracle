"""Wire-level invariants: commit before first card, drafts never become receipts."""

from uuid import uuid4

import pytest

from app.models.chat_session import ChatSessionEvent
from app.services import chat_sessions
from tests.test_chat_api import SESSIONS, URL, event_payload, event_payloads
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import mock_dsh as mock_dsh
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search
from tests.test_verified_lookup import published as published

V2 = {"X-Answer-Delivery": "preview-v2"}
QUESTION = "《证券公司风险处置条例》第六条原文"


def test_receipt_is_opt_in_and_same_as_done_not_a_new_commit(published):
    client = published.client
    sid = client.post(SESSIONS).json()["id"]
    payload = dict(question=QUESTION, session_id=sid, request_id=str(uuid4()))
    wire = client.post(URL, json=payload, headers=V2).text
    pg = event_payload(wire, "paragraph")
    done = event_payload(wire, "done")
    assert wire.index("event: paragraph") < wire.index("event: done")
    assert pg == {
        "text": done["answer"],
        **{k: v for k, v in done.items() if k not in {"answer", "turn_id"}},
    }
    assert pg["evidence_review"] == {"state": "linked", "notes": []}
    assert pg["checks"][0]["state"] == "verified"
    assert pg["status"] == "answered"
    with published.db() as db:
        checkpoint = (
            db.query(ChatSessionEvent)
            .filter_by(kind="paragraph")
            .one()
            .payload["result"]
        )
    assert checkpoint["status"] == "partial" and "checks" not in checkpoint
    replay = client.post(URL, json=payload, headers=V2).text
    assert "event: paragraph" not in replay and event_payload(replay, "done") == done
    for headers in ({}, {"X-Answer-Delivery": "checkpointed"}):
        legacy = client.post(URL, json={"question": QUESTION}, headers=headers).text
        assert set(event_payload(legacy, "paragraph")) == {
            "text",
            "verified",
            "citations",
        }


def test_lost_checkpoint_cannot_publish_receipt(published, monkeypatch):
    async def lost(*args):
        return False

    monkeypatch.setattr(chat_sessions, "checkpoint_turn", lost)
    wire = published.client.post(URL, json={"question": QUESTION}, headers=V2).text
    assert event_payload(wire, "error")["code"] == "CHAT_TURN_EXPIRED"
    assert "event: paragraph" not in wire and "event: done" not in wire


@pytest.mark.parametrize("failed", [False, True])
def test_delta_is_ephemeral_even_after_first_model_attempt(search, mock_bridge, failed):
    async def frames(*args):
        yield {"type": "start", "attempt": 1}
        yield {"type": "text", "text": "未经核验的"}
        yield {"type": "text", "text": "临时假设"}
        yield (
            {"type": "error"} if failed else {"type": "done", "text": "仍需补充材料。"}
        )

    mock_bridge(frames)
    wire = search.client.post(URL, json={"question": "如何核对？"}, headers=V2).text
    assert [d["text"] for d in event_payloads(wire, "answer_delta")] == [
        "未经核验的",
        "临时假设",
    ]
    if failed:
        assert "event: error" in wire and "event: paragraph" not in wire
    else:
        assert "checks" not in event_payload(wire, "paragraph")
        assert "verified" not in event_payload(wire, "done")
    sid = event_payload(wire, "turn")["session_id"]
    assert "临时假设" not in search.client.get(f"{SESSIONS}/{sid}").text


@pytest.mark.parametrize("bad", ["≥8%", "**5%**", "高于6%", "≤6%"])
def test_only_mismatched_floor_cell_is_withheld(bad):
    from tests.test_claim_review import reference, run

    source = reference(
        88,
        "某管理办法",
        "第八条",
        "第八条 核心一级资本充足率不得低于5%。一级资本充足率不得低于6%。资本充足率不得低于8%。",
    )
    draft = f"|指标|最低要求|\n|---|---|\n|一级资本充足率|{bad}@|\n|资本充足率|≥8%@|"
    result = run("按表列出", draft, [source])
    assert result.status == "partial" and result.evidence_review.state == "needs_review"
    assert "|一级资本充足率|请核对原文[1]|" in result.answer
    assert "|资本充足率|≥8%[1]|" in result.answer
    assert result.checks[0].citations == [1] and result.checks[0].state == "conflict"


@pytest.mark.parametrize(
    ("column", "rate"), [("最低要求", "≥6%"), ("实际值", "8%"), ("拟调整目标", "8%")]
)
def test_table_does_not_treat_user_values_as_minima(column, rate):
    from tests.test_claim_review import reference, run

    source = reference(
        88,
        "某管理办法",
        "第八条",
        "第八条 一级资本充足率不得低于6%。资本充足率不得低于8%。",
    )
    draft = f"指标 | {column}\n---|---\n一级资本充足率 | {rate}@"
    result = run("按表列出", draft, [source])
    assert result.status == "answered" and rate + "[1]" in result.answer
