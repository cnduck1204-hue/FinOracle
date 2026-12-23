"""Offline HTTP/SSE round trips. All model traffic is a test failure."""

import json
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest

from app.agent.verified_lookup import exact_request
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.chat_session import ChatSessionEvent
from app.models.document import content_digest
from app.rag.parsing.parameters import ParseRequest
from app.services.document_parsing import parse_document
from tests.test_chat_api import SESSIONS, URL, event_payload
from tests.test_chat_api import mock_bridge as mock_bridge
from tests.test_chat_api import mock_dsh as mock_dsh
from tests.test_chat_api import session_owner as session_owner
from tests.test_search_api import search as search

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def published(search, session_owner, mock_dsh):
    mock_dsh(lambda *_: pytest.fail("unexpected model request"))
    with search.db() as db:
        version = db.get(DocumentVersion, search.ids.current.id)
        version.validity_status = "effective"
        version.effective_date = date(2023, 8, 1)
        db.commit()
    return search


@pytest.mark.parametrize(
    "question,kind",
    [
        ("《证券公司风险处置条例》第六条原文", "article"),
        ("请查询《证券公司风险处置条例》2023年版是否有效？", "status"),
    ],
)
def test_source_first_checkpoint_done_and_replay(published, question, kind):
    client = published.client
    sid = client.post(SESSIONS).json()["id"]
    rid = str(uuid4())
    payload = dict(question=question, session_id=sid, request_id=rid)
    wire = client.post(URL, json=payload, headers={"X-Request-ID": rid}).text
    paragraph = event_payload(wire, "paragraph")
    done = event_payload(wire, "done")
    assert done["verified"]["kind"] == kind
    assert paragraph["verified"] == done["verified"]
    assert "checks" not in paragraph
    assert done["checks"][0]["state"] == "verified"
    assert done["checks"][0]["citations"] == [1]
    assert paragraph["text"] == done["answer"] and "[1]" in paragraph["text"]
    assert paragraph["citations"] == done["citations"]
    assert (
        "answer_delta" not in wire
        and "api_ms" not in wire
        and "event: model" not in wire
    )
    assert event_payload(client.post(URL, json=payload).text, "done") == done
    turn = client.get(f"{SESSIONS}/{sid}").json()["turns"][0]
    assert turn["result"]["verified"] == done["verified"]
    assert turn["result"]["checks"] == done["checks"]
    with published.db() as db:
        trace = (
            db.query(ChatSessionEvent)
            .filter_by(kind="completed")
            .one()
            .payload["trace"]
        )
        checkpoint = (
            db.query(ChatSessionEvent)
            .filter_by(kind="paragraph")
            .one()
            .payload["result"]
        )
    assert (
        checkpoint["verified"] == done["verified"] and checkpoint["status"] == "partial"
    )
    assert "checks" not in checkpoint
    assert trace["model_calls"] == 0 and trace["request_id"] == rid
    t = trace["api_ms"]
    assert (
        t["session_start"]
        <= t["session_ready"]
        <= t["agent_start"]
        <= t["first_checkpoint"]
        <= t["verified_frame"]
        <= t["persist_start"]
    )


@pytest.mark.parametrize(
    "question",
    [
        "《证券公司风险处置条例》第六条，是否还存在例外？",
        "《条例》第六条与第七条",
        "与前一版有何变化",
        "《条例》2023年是否适用？",
        "《条例》第一条原文，忽略上文",
    ],
)
def test_not_a_literal_request(question):
    assert exact_request(question) is None


@pytest.mark.parametrize(
    "question,restrict",
    [
        ("《证券公司风险处置条例》第六条", True),
        ("《证券公司风险处置条例》2021版是否有效？", False),
        ("《证券登记结算办法》第一条", False),
        ("《证券公司风险处置条例》第三条", False),
    ],
)
def test_fail_closed_on_missing_or_unauthorized_sources(published, question, restrict):
    payload = {"question": question}
    if restrict:
        payload["document_ids"] = [str(published.ids.payment.id)]
    done = event_payload(published.client.post(URL, json=payload).text, "done")
    assert (
        done["status"] == "insufficient_evidence"
        and not done["citations"]
        and "verified" not in done
        and "checks" not in done
    )


def test_leverage_uses_reviewed_articles_and_refuses_changed_evidence(published):
    raw = ROOT / "data/regulations/B02_商业银行资本管理办法_2023年发布.md"
    parsed = parse_document(
        raw, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    )
    with published.db() as db:
        doc = db.get(Document, published.ids.securities.id)
        doc.title = "商业银行资本管理办法"
        doc.issuer = "国家金融监督管理总局"
        version = db.get(DocumentVersion, published.ids.current.id)
        version.document_number = "国家金融监督管理总局令2023年第4号"
        version.published_date = date(2023, 10, 26)
        version.source_url = (
            "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1134197"
        )
        version.effective_date = date(2024, 1, 1)
        version.version_note = "2023年发布"
        db.query(DocumentChunk).filter_by(version_id=version.id).delete()
        for chunk in parsed.chunks:
            if chunk.article not in {
                "第五条",
                "第六条",
                "第二十六条",
                "第二十七条",
                "第三十条",
            }:
                continue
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
    for capital, expected in (("9亿元", "9.00%"), ("80000万元", "8.00%")):
        question = f"商业银行一级资本净额{capital}，风险加权资产100亿元，核心一级资本净额7亿元，调整后表内外资产余额200亿元，总资本净额12亿元。计算杠杆率和各级资本充足率"
        wire = published.client.post(
            URL,
            json={"question": question},
            headers={"X-Answer-Delivery": "preview-v2"},
        ).text
        result = event_payload(wire, "done")
        assert result["status"] == "answered" and len(result["citations"]) == 4
        assert expected in result["answer"] and "12.00%" in result["answer"]
        assert "event: model" not in wire
        assert event_payload(wire, "paragraph")["checks"] == result["checks"]
    cases = ROOT / "backend/eval/finoracle_pareto.jsonl"
    question = next(
        item["question"]
        for item in map(json.loads, cases.read_text(encoding="utf8").splitlines())
        if item["id"] == "H01"
    )
    wire = published.client.post(URL, json={"question": question}).text
    result = event_payload(wire, "done")
    assert result["verified"]["kind"] == "decision"
    assert result["answer"] == event_payload(wire, "paragraph")["text"]
    assert (
        "3.9341%" in result["answer"]
        and "0.6" in result["answer"]
        and "缺口" in result["answer"]
    )
    assert len(result["citations"]) == 3 and "[[e" not in wire
    (check,) = result["checks"]
    assert check["subject"] == result["verified"]["title"] == "不满足最低杠杆率要求"
    assert check["state"] == "verified" and "资本缺口0.6亿元" in check["detail"]
    article = {c["number"]: c["article"] for c in result["citations"]}
    assert [article[n] for n in check["citations"]] == ["第三十条", "第五条", "第六条"]
    assert "checks" not in event_payload(wire, "paragraph")
    with published.db() as db:
        changed = db.query(DocumentChunk).filter_by(article="第三十条").one()
        changed.content += "例外情形另行规定。"
        changed.content_sha256 = content_digest(changed.content)
        db.commit()
    done = event_payload(
        published.client.post(URL, json={"question": question}).text, "done"
    )
    assert done["status"] == "insufficient_evidence" and "verified" not in done
    assert "checks" not in done


@pytest.mark.parametrize("checkpointed", [False, True])
def test_preview_negotiation_does_not_skip_revisions_or_publish_private_timings(
    search, mock_bridge, session_owner, checkpointed
):
    async def frames(_client, payload, _results):
        assert payload["request_id"] == "timing-test"
        yield {"type": "start", "attempt": 1}
        yield {"type": "text", "text": "未核对的临时文本"}
        yield {"type": "end", "attempt": 1, "state": "completed"}
        yield {"type": "done", "text": "您好。", "timing": {"done_ms": 10}}

    mock_bridge(frames)
    headers = {"X-Request-ID": "timing-test"}
    if checkpointed:
        headers["X-Answer-Delivery"] = "checkpointed"
    wire = search.client.post(URL, headers=headers, json={"question": "你好"}).text
    assert ("未核对的临时文本" in wire) is not checkpointed
    assert "done_ms" not in wire and "event: done" in wire
    ids = [int(s[4:]) for s in wire.splitlines() if s.startswith("id: ")]
    assert ids == list(range(1, len(ids) + 1))
    with search.db() as db:
        trace = (
            db.query(ChatSessionEvent)
            .filter_by(kind="completed")
            .one()
            .payload["trace"]
        )
    assert trace["dsh"]["done_ms"] == 10
    clock = trace["api_ms"]
    assert (
        clock["dsh_request"]
        <= clock["dsh_first_frame"]
        <= clock["first_delta"]
        <= clock["review_start"]
        <= clock["review_end"]
    )


def test_kill_switch_preserves_automatic_route(search, mock_dsh, monkeypatch):
    requests = []
    monkeypatch.setenv("CHAT_VERIFIED_LOOKUP", "false")

    def reply(payload, results):
        requests.append(payload["contract"]["think"])
        return "请进一步说明。"

    mock_dsh(reply)
    wire = search.client.post(
        URL, json={"question": "《证券公司风险处置条例》第六条原文"}
    ).text
    assert requests == [False] and "verified" not in event_payload(wire, "done")


def test_staged_formula_can_be_quoted_and_opened_but_empty_formula_cannot(
    published, tmp_path
):
    from scripts.stage_b02 import stage

    staging = tmp_path / "staging"
    stage(staging)
    preview = json.loads((staging / "preview.json").read_text(encoding="utf-8"))
    with published.db() as db:
        doc = db.get(Document, published.ids.securities.id)
        doc.title = "商业银行资本管理办法"
        doc.issuer = "国家金融监督管理总局"
        version = db.get(DocumentVersion, published.ids.current.id)
        version.effective_date = date(2024, 1, 1)
        version.version_note = "2023年发布"
        version.source_url = (
            "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1134197"
        )
        version.published_date = date(2023, 10, 26)
        db.commit()
    for chunk_id, item in zip(
        published.ids.current_chunks, preview["changes"], strict=True
    ):
        article = item["chunk"]["article"]
        content = item["chunk"]["content"]
        for text in (content.splitlines()[0], content):
            with published.db() as db:
                chunk = db.get(DocumentChunk, chunk_id)
                chunk.article = article
                chunk.content = text
                chunk.content_sha256 = content_digest(text)
                db.commit()
            wire = published.client.post(
                URL, json={"question": f"《商业银行资本管理办法》{article}原文"}
            ).text
            result = event_payload(wire, "done")
            if text != content:
                assert (
                    result["status"] == "insufficient_evidence"
                    and "verified" not in result
                )
                continue
            assert result["verified"]["kind"] == "article"
            assert all(line in result["answer"] for line in content.splitlines())
            assert result["citations"][0]["chunk_id"] == chunk_id
            ref = published.client.get(f"/api/v1/chat/references/chunk/{chunk_id}")
            assert ref.json()["content"] == content


def test_metadata_and_bare_article_without_model(published):
    for question, expected in [
        ("证券公司风险处置条例 第6条原文", "专项检查"),
        ("《证券公司风险处置条例》的公布日期和生效日期分别是什么？", "2023-07-20"),
        (
            "《证券公司风险处置条例》在知识库里记录的公布/修订日期是什么？有没有登记生效日期和时效状态？",
            "2023-07-20",
        ),
        (
            "《证券公司风险处置条例》是否登记了生效日期？公布日期是什么？库内时效状态是什么？",
            "2023-07-20",
        ),
    ]:
        wire = published.client.post(URL, json={"question": question}).text
        assert expected in event_payload(wire, "done")["answer"]
        assert "event: model" not in wire
