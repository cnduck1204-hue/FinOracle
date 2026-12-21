"""Scope, publication and checked text precede any optional metric view."""

from datetime import date

from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.verified_lookup import _quoted_floors
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.document import content_digest
from tests.test_chat_api import SESSIONS, URL, event_payload
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import mock_dsh as mock_dsh
from tests.test_chat_api import session_owner as session_owner
from tests.test_claim_review import BANK, INSURANCE, reference
from tests.test_claim_review import corpus as corpus
from tests.test_search_api import search as search
from tests.test_verified_lookup import published as published

FLOORS = [
    ("核心一级资本充足率", "≥5%"),
    ("一级资本充足率", "≥6%"),
    ("资本充足率", "≥8%"),
]


def project(source):
    context = ChatContext(as_of=date(2026, 12, 21))
    evidence = TurnEvidence()
    evidence.record({"evidence": context.add_evidence([source])})
    return _quoted_floors(source, evidence, context)


def test_trigger_requires_full_reviewed_edition(corpus):
    item = corpus[BANK, "第二十六条"]
    assert project(item) == FLOORS
    for text in (
        item.content.replace("5%", "6%"),
        item.content + "\n另有例外。",
        item.content.replace("不得低于", "高于"),
    ):
        assert not project(item.model_copy(update={"content": text}))
    assert not project(
        reference(1, "其他制度", item.article, item.content, "2023年发布", "2024-01-01")
    )
    assert not project(corpus[INSURANCE, "第八条"])
    assert not project(corpus[BANK, "第三十条"])
    for change in (
        {"version_note": "其他版本"},
        {"validity_status": "unknown"},
        {"expiry_date": date(2026, 12, 21)},
    ):
        assert not project(
            item.model_copy(update={"version": item.version.model_copy(update=change)})
        )


def test_projected_quote_preserves_full_text_receipt_and_history(published, corpus):
    source = corpus[BANK, "第二十六条"]
    with published.db() as db:
        doc = db.get(Document, published.ids.securities.id)
        doc.title = BANK
        v = db.get(DocumentVersion, published.ids.current.id)
        v.effective_date = source.version.effective_date
        v.version_note = source.version.version_note
        v.document_number = "国家金融监督管理总局令2023年第4号"
        chunk = db.get(DocumentChunk, published.ids.current_chunks[0])
        chunk.article, chunk.content = source.article, source.content
        chunk.content_sha256 = content_digest(chunk.content)
        db.commit()
    sid = published.client.post(SESSIONS).json()["id"]
    question = f"《{BANK}》第二十六条原文"
    wire = published.client.post(
        URL,
        json={"session_id": sid, "question": question},
        headers={"X-Answer-Delivery": "checkpointed"},
    ).text
    done = event_payload(wire, "done")
    pg = event_payload(wire, "paragraph")
    history = published.client.get(f"{SESSIONS}/{sid}").json()["turns"][0]["result"]
    assert history["as_of"] == done["as_of"]
    assert pg["verified"] == done["verified"] == history["verified"]
    assert [tuple(entry) for entry in done["verified"]["metrics"]] == FLOORS
    assert history["answer"] == done["answer"] == pg["text"]
    assert all(line in done["answer"] for line in source.content.splitlines())
    assert done["checks"][0]["citations"] == [1] and len(done["citations"]) == 1
    assert "event: model" not in wire and "event: answer_delta" not in wire
    denied = published.client.post(
        URL,
        json={"question": question, "document_ids": [str(published.ids.payment.id)]},
    ).text
    assert "verified" not in event_payload(denied, "done")
