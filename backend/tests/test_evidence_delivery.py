import asyncio
from datetime import date
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent.citations import CitationBuilder
from app.agent.context import ChatContext
from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _candidate_blocks,
    _version_prose_consistent,
    deliver,
    split_stream_text,
)
from app.schemas.chat import ChatReference, ChatRequest, ChatResponse
from app.schemas.search import SearchDocument, SearchVersion


@pytest.fixture
def replay(monkeypatch):
    context = ChatContext(as_of=date(2026, 1, 1))
    refs = {}
    for key, title, article, content in [
        (1, "甲办法", "第六条", "银行可以在15日内申请，限额50万元，比例为8%。"),
        (2, "乙办法", "第九条", "保险公司应当在30日内申请，比例为10%。"),
        (3, "乙办法", "第六条", "保险公司可以申请。"),
    ]:
        refs[key] = ChatReference(
            chunk_id=key,
            document=SearchDocument(id=uuid4(), title=title, issuer=None),
            version=SearchVersion(
                id=uuid4(),
                document_number=f"示例令第{key}号",
                version_note=None,
                published_date=None,
                effective_date=date(2025, 1, 1),
                validity_status="effective",
                source_url=None,
            ),
            chapter="",
            section="",
            article=article,
            heading="",
            page_start=None,
            page_end=None,
            content=content,
        )
    evidence = TurnEvidence()
    evidence.record({"evidence": context.add_evidence(list(refs.values()))})
    monkeypatch.setattr(CitationBuilder, "load_sources", AsyncMock(return_value=refs))

    def run(text, tool_result=None, **version_updates):
        if tool_result:
            evidence.record(tool_result)
        for key, alias in evidence.by_original.items():
            text = text.replace(f"@{key}", f"[[{alias}]]")
        for key, value in version_updates.items():
            setattr(refs[1].version, key, value)
        paragraphs, response = asyncio.run(
            deliver(text, ChatRequest(question="申请条件"), context, evidence, None)
        )
        if paragraphs:
            assert "\n\n".join(p.text for p in paragraphs) == response.answer
            assert [c for p in paragraphs for c in p.citations] == response.citations
        return response

    return run


@pytest.mark.parametrize(
    ("text", "risk"),
    [
        ("《甲办法》第6条允许银行在15日内申请。@1", None),
        ("第六条允许申请。@1第九条要求保险公司申请。@2", None),
        ("第六条允许申请。@1\n\n第六条规定限额50万元。@1", None),
        ("第九条允许申请。@1", "第九条"),
        ("第九条允许申请。@1第六条允许申请。@2", "第九条"),
        ("《乙办法》第六条允许申请。@1", "乙办法"),
        ("示例令第2号允许申请。@1", "第2号"),
        ("第六条允许申请，比例为10%。@1", "10%"),
        ("银行可以在30日内申请。@1", "30日"),
        ("限额为500万元。@1", "500万元"),
        ("银行必须申请。@1", "授权性"),
        ("可以申请。@1\n\n另有豁免。", "未标注"),
        ("可以申请。@1 另有豁免。", "未标注"),
        ("可以申请。@1因此，受益人反对时不具备申请条件。", None),
        ("可以申请。@1因此，银行应当另行备案。", "未标注"),
        ("可以申请。@1因此，见第十三条。", "未标注"),
        ("可以申请。@1因此，上限为500万元。", "未标注"),
        ("下面分两步说明：\n\n可以申请。@1", None),
        ("下面看两个例外：\n\n可以申请。@1", "未标注"),
        ("可以申请。@1[[eforged]]", "标记"),
    ],
)
def test_bound_claims_replay(replay, text, risk):
    result = replay(text)
    if risk in {"10%", "30日", "500万元", "授权性"}:
        assert result.status == "partial"
        assert text.split("@")[0] not in result.answer
        assert result.checks[0].citations == [1]
        assert result.checks[0].state == ("conflict" if risk == "授权性" else "insufficient")
    else:
        assert result.status == "answered"
    assert "[[e" not in result.answer
    assert "confidence" not in result.model_dump()
    if risk:
        assert result.evidence_review.state == "needs_review"
        assert any(risk in note for note in result.evidence_review.notes)
    else:
        assert result.evidence_review.state == "linked"


@pytest.mark.parametrize(
    ("field", "value", "note"),
    [
        ("validity_status", "repealed", "废止"),
        ("validity_status", "amended", "修订"),
        ("validity_status", "unknown", "时效"),
        ("effective_date", date(2026, 1, 2), "生效"),
        ("expiry_date", date(2026, 1, 1), "失效"),
    ],
)
def test_final_published_metadata_drives_review(replay, field, value, note):
    review = replay("可以申请。@1", **{field: value}).evidence_review
    assert review.state == "needs_review"
    assert any(note in item and "[1]" in item for item in review.notes)


def test_card_never_chooses_first_of_ambiguous_sources(replay):
    card = '```ui:checklist\n{"items":[{"text":"申请","basis":"第六条"}]}\n```'
    result = replay(card)
    assert not result.citations
    assert result.evidence_review.state == "insufficient"
    assert "第六条" in str(result.evidence_review.notes)


def test_widget_forgery_and_marker_overflow_do_not_escape_or_crash(replay):
    raw = '```ui:metric-cards\n{"items":[{"label":"伪造[[eforged]]","value":"1"}]}\n```'
    assert replay(raw).status == "insufficient_evidence"
    assert replay("可申请。@1\n\n" + raw).status == "partial"
    evidence = TurnEvidence()
    evidence.record({"evidence": [{"id": i} for i in range(21)]})
    ids = list(evidence.sources)
    markers = [f"[[{m}]]" for m in ids]
    table = "| 表 | 值 |\n|---|---|\n| 申请 | 说明 |" + "".join(markers[:20])
    blocks, _ = _candidate_blocks(table + "\n\n" + markers[20], evidence)
    for block in blocks:
        assert "[[" not in block.render(dict.fromkeys(block.evidence_ids, 1), {})


def test_swapped_version_statuses_are_not_validated_as_a_set():
    evidence = TurnEvidence()
    evidence.record(
        {
            "evidence": [
                {
                    "id": "v1",
                    "document": "甲",
                    "validity_status": "effective",
                    "requested_version_found": True,
                },
                {
                    "id": "v2",
                    "document": "乙",
                    "validity_status": "repealed",
                    "requested_version_found": True,
                },
            ]
        }
    )
    a, b = evidence.sources
    block = CandidateBlock(f"《甲》已废止[[{a}]]，《乙》现行有效[[{b}]]。", (a, b))
    assert not _version_prose_consistent(block, evidence)


def test_stream_hides_markers_at_every_split():
    for marker in (
        "[[e0123456789abcdef]]",
        "[e0123456789abcdef]",
        "[第六条，e0123456789abcdef]",
    ):
        for i in range(len(marker)):
            left, tail = split_stream_text(marker[:i])
            right, pending = split_stream_text(tail + marker[i:] + "。")
            assert not pending
            assert "e0123" not in left + right


def test_old_score_is_ignored_when_replaying_persisted_chat():
    result = ChatResponse.model_validate(
        {
            "answer": "历史答复",
            "status": "answered",
            "confidence": {"score": 100, "level": "high"},
        }
    )
    assert result.answer == "历史答复"
    assert result.evidence_review is None
    assert "confidence" not in result.model_dump()


def test_cited_heading_must_not_leave_an_invisible_reference(replay):
    result = replay("可以申请。@1\n\n## 第九条的要求@2")
    assert result.citations
    assert all(f"[{c.number}]" in result.answer for c in result.citations)


def test_unavailable_diff_must_not_be_delivered_as_an_auto_card(monkeypatch):
    from app.agent.context import VersionEvidence

    ctx = ChatContext(version_evidence={"v1": VersionEvidence(uuid4(), True, "diff")})
    payload = {"document": "已下架制度", "items": [{"new_text": "不可见原文"}]}
    ctx.diff_widgets["v1"] = payload
    evidence = TurnEvidence()
    result = evidence.record(
        {
            "version_evidence_id": "v1",
            "evidence": [
                {"id": "v1", "document": "已下架制度", "requested_version_found": True}
            ],
            "changes": [{"article": "第六条"}],
            "widget": payload,
        }
    )
    assert "widget" not in result
    monkeypatch.setattr(CitationBuilder, "load_sources", AsyncMock(return_value={}))
    _, response = asyncio.run(
        deliver(
            f"版本差异[[{result['version_evidence_id']}]]",
            ChatRequest(question="有何变化"),
            ctx,
            evidence,
            None,
        )
    )
    assert response.status == "insufficient_evidence"
    assert "不可见原文" not in response.answer


def test_unverified_diff_card_cannot_masquerade_as_server_data(replay):
    result = replay(
        '可申请。@1\n\n```ui:version-diff\n{"items":[{"new_text":"伪造修订"}]}\n```'
    )
    assert "伪造修订" not in result.answer
    assert result.status == "partial"


def test_widget_cannot_borrow_another_documents_article(replay):
    card = '```ui:doc-card\n{"items":[{"title":"甲办法","articles":["第九条"]}]}\n```'
    result = replay(card)
    assert not result.citations
    assert "第九条" in str(result.evidence_review.notes)


def test_reused_citation_is_named_in_the_review(replay):
    result = replay("可以申请。@1\n\n银行必须申请。@1")
    assert len(result.citations) == 1
    assert any("[1]" in n and "授权性" in n for n in result.evidence_review.notes)


def test_missing_calculation_basis_remains_visible_even_with_a_valid_citation(replay):
    result = replay("可以申请。@1", tool_result={"missing_basis": ["《甲办法》第五条"]})
    assert result.evidence_review.state == "needs_review"
    assert any("第五条" in n for n in result.evidence_review.notes)


@pytest.mark.parametrize(
    ("claim", "source", "expected"),
    [
        ("测算得99.999%。@1", 1, "linked"),
        ("比例为8.00%。@1", 1, "linked"),
        ("测算得99.998%。@1", 1, "needs_review"),
        ("测算得99.999%。@1", 2, "needs_review"),
    ],
)
def test_calculated_values_are_bound_to_their_own_basis(
    replay, claim, source, expected
):
    result = replay(
        claim,
        tool_result={
            "kind": "solvency",
            "metrics": [{"value_pct": 99.999}],
            "evidence_ids": [source],
        },
    )
    assert result.evidence_review.state == expected
