import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent import regulations
from app.agent.citations import compute_confidence
from app.agent.context import ChatContext
from app.agent.delivery import _strip_orphan_headings, _validity_supported
from app.agent.regulations import StatusArguments, get_document_status
from app.agent.tools import SearchArguments, parse_tool_arguments
from app.schemas.chat import ChatChunkCitation, ChatParagraph
from app.schemas.search import SearchDocument, SearchVersion


def _make_chunk_citation(number: int, validity_status: str) -> ChatChunkCitation:
    return ChatChunkCitation(
        number=number,
        chunk_id=number,
        document=SearchDocument(id=uuid4(), title="测试制度", issuer="监管机构"),
        version=SearchVersion(
            id=uuid4(),
            document_number=None,
            version_note="测试版",
            published_date=None,
            effective_date=date(2013, 1, 1) if validity_status == "repealed" else date(2024, 1, 1),
            validity_status=validity_status,  # type: ignore[arg-type]
            source_url=None,
        ),
        chapter="第一章",
        section="",
        article=f"第{number}条",
        heading="",
        page_start=1,
        page_end=1,
    )


def test_search_knowledge_arguments_expose_include_repealed():
    default_args = parse_tool_arguments("search_knowledge", {"query": "资本充足率"})
    assert isinstance(default_args, SearchArguments)
    assert default_args.include_repealed is False

    historical_args = parse_tool_arguments(
        "search_knowledge",
        {"query": "商业银行资本管理办法 试行", "include_repealed": True},
    )
    assert isinstance(historical_args, SearchArguments)
    assert historical_args.include_repealed is True


def test_validity_supported_accepts_matching_effective_date_metadata():
    chunk = {
        "content": "第二十六条 商业银行各级资本充足率不得低于如下最低要求。",
        "article": "第二十六条",
        "effective_date": "2024-01-01",
    }
    # Matches version metadata effective_date -> allowed
    assert _validity_supported("本办法自2024年1月1日起施行。", [chunk]) is True
    assert _validity_supported("该办法自 2024-01-01 起施行。", [chunk]) is True
    # Wrong date -> still blocked
    assert _validity_supported("本办法自2020年1月1日起施行。", [chunk]) is False
    # Current status assertion without get_document_status -> still blocked
    assert _validity_supported("本办法现行有效，自2024年1月1日起施行。", [chunk]) is False

    # Repealed chunk metadata supports stating "已废止" without dropping the paragraph
    repealed_chunk = {
        "content": "第二十三条 商业银行各级资本充足率不得低于如下最低要求。",
        "article": "第二十三条",
        "validity_status": "repealed",
    }
    assert _validity_supported("该试行办法现已废止。", [repealed_chunk]) is True
    assert _validity_supported("该试行办法现行有效。", [repealed_chunk]) is False


def test_strip_orphan_headings_removes_empty_sections():
    paragraphs = [
        ChatParagraph(text="## 结论", citations=[]),
        ChatParagraph(text="正文内容。", citations=[]),
        ChatParagraph(text="## 判断依据", citations=[]),
        ChatParagraph(text="## 提示", citations=[]),
        ChatParagraph(text="提示内容。", citations=[]),
        ChatParagraph(text="## 末尾空标题", citations=[]),
    ]
    cleaned = _strip_orphan_headings(paragraphs)
    assert [p.text for p in cleaned] == [
        "## 结论",
        "正文内容。",
        "## 提示",
        "提示内容。",
    ]


def test_compute_confidence_softens_repealed_penalty_for_historical_questions():
    repealed = _make_chunk_citation(1, "repealed")
    effective = _make_chunk_citation(2, "effective")

    # Historical question citing repealed + effective -> softened penalty (-5 instead of -25)
    historical = compute_confidence(
        "answered",
        [ChatParagraph(text="2020年适用试行版[1]，现行适用2023版[2]", citations=[repealed, effective])],
        [repealed, effective],
        question="2020年商业银行适用哪个资本管理办法？",
    )
    assert historical is not None
    assert historical.score == 85
    assert historical.level == "high"
    assert any("废止" in reason for reason in historical.reasons)

    # Non-historical question citing only repealed -> keeps strict -25 penalty
    non_historical = compute_confidence(
        "answered",
        [ChatParagraph(text="按规定执行[1]", citations=[repealed])],
        [repealed],
        question="商业银行资本充足率最低要求是多少？",
    )
    assert non_historical is not None
    assert non_historical.score == 61
    assert any("时效风险" in reason for reason in non_historical.reasons)


def test_compute_confidence_excludes_headings_and_caps_self_declared_gap():
    c1 = _make_chunk_citation(1, "effective")
    c2 = _make_chunk_citation(2, "effective")

    # Pure Markdown headings should not dilute citation coverage
    structured = compute_confidence(
        "answered",
        [
            ChatParagraph(text="## 结论", citations=[]),
            ChatParagraph(text="符合最低要求[1]", citations=[c1]),
            ChatParagraph(text="## 依据", citations=[]),
            ChatParagraph(text="详见第二十六条[2]", citations=[c2]),
        ],
        [c1, c2],
    )
    assert structured is not None
    assert structured.score == 100
    assert structured.level == "high"

    # Self-declared gap caps score at 72 (medium) even with valid effective citations
    with_gap = compute_confidence(
        "answered",
        [
            ChatParagraph(text="## 结论", citations=[]),
            ChatParagraph(text="法律层面要求向协会登记[1][2]", citations=[c1, c2]),
            ChatParagraph(text="## 说明与缺口", citations=[]),
            ChatParagraph(text="具体登记条件未在本库中检索到可核对条文。", citations=[]),
        ],
        [c1, c2],
    )
    assert with_gap is not None
    assert with_gap.score == 72
    assert with_gap.level == "medium"
    assert any("资料缺口" in reason for reason in with_gap.reasons)


def test_get_document_status_surfaces_repealed_predecessor_and_resolves_version_hint(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _run():
        await _run_get_document_status_case(monkeypatch)

    asyncio.run(_run())


async def _run_get_document_status_case(monkeypatch: pytest.MonkeyPatch):
    new_doc_id = uuid4()
    new_ver_id = uuid4()
    old_doc_id = uuid4()
    old_ver_id = uuid4()

    new_doc = SimpleNamespace(
        id=new_doc_id, title="商业银行资本管理办法", issuer="国家金融监督管理总局"
    )
    new_ver = SimpleNamespace(
        id=new_ver_id,
        file_name="B02.md",
        file_type="md",
        document_number="国家金融监督管理总局令2023年第4号",
        version_note="2023年发布",
        published_date=date(2023, 10, 26),
        effective_date=date(2024, 1, 1),
        expiry_date=None,
        validity_status="effective",
        validity_checked_at=None,
        source_url="https://example.test/new",
    )
    old_doc = SimpleNamespace(
        id=old_doc_id,
        title="商业银行资本管理办法（试行）",
        issuer="中国银行业监督管理委员会",
    )
    old_ver = SimpleNamespace(
        id=old_ver_id,
        file_name="B03.md",
        file_type="md",
        document_number="中国银行业监督管理委员会令2012年第1号",
        version_note="2012年发布（已废止）",
        published_date=date(2012, 6, 7),
        effective_date=date(2013, 1, 1),
        expiry_date=None,
        validity_status="repealed",
        validity_checked_at=None,
        source_url="https://example.test/old",
    )

    class _FakeSession:
        def begin(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return None

                async def __aexit__(self_inner, exc_type, exc, tb):
                    return False

            return _Ctx()

    class _FakeDocRepo:
        def __init__(self, _session):
            pass

        match_published_reference = AsyncMock(
            return_value=[
                SimpleNamespace(
                    document_id=new_doc_id,
                    title=new_doc.title,
                    version_id=new_ver_id,
                    document_number=new_ver.document_number,
                )
            ]
        )
        published_with_document = AsyncMock(return_value=[(new_ver, new_doc)])

    class _FakeGraphRepo:
        def __init__(self, _session):
            pass

        visible_from = AsyncMock(
            return_value=[
                SimpleNamespace(
                    source_document_id=new_doc_id,
                    target_document_id=old_doc_id,
                    relation_type="repeals",
                )
            ]
        )
        published_documents = AsyncMock(return_value={old_doc_id: (old_doc, old_ver)})

    monkeypatch.setattr(regulations, "DocumentVersionRepository", _FakeDocRepo)
    monkeypatch.setattr(regulations, "GraphRepository", _FakeGraphRepo)

    # 1. Without version_hint: returns 2023 version + repealed_documents hint
    ctx1 = ChatContext()
    res1 = await get_document_status(
        StatusArguments(document="商业银行资本管理办法"),
        None,
        _FakeSession(),  # type: ignore[arg-type]
        ctx1,
    )
    assert "error" not in res1
    assert res1["evidence"][0]["document"] == "商业银行资本管理办法"
    assert len(res1["repealed_documents"]) == 1
    assert res1["repealed_documents"][0]["title"] == "商业银行资本管理办法（试行）"
    assert res1["repealed_documents"][0]["effective_date"] == "2013-01-01"

    # 2. With version_hint="2012年版": resolves directly to repealed predecessor
    ctx2 = ChatContext()
    res2 = await get_document_status(
        StatusArguments(document="商业银行资本管理办法", version_hint="2012年版"),
        None,
        _FakeSession(),  # type: ignore[arg-type]
        ctx2,
    )
    assert "error" not in res2
    assert res2["evidence"][0]["document"] == "商业银行资本管理办法（试行）"
    assert res2["evidence"][0]["requested_version_found"] is True

    # 3. With historical applicability year version_hint="2020年": resolves via effective period
    ctx3 = ChatContext()
    res3 = await get_document_status(
        StatusArguments(document="商业银行资本管理办法", version_hint="2020年"),
        None,
        _FakeSession(),  # type: ignore[arg-type]
        ctx3,
    )
    assert "error" not in res3
    assert res3["evidence"][0]["document"] == "商业银行资本管理办法（试行）"
    assert res3["evidence"][0]["requested_version_found"] is True

    # 4. Year outside any known edition's effective period still returns VERSION_NOT_FOUND
    ctx4 = ChatContext()
    res4 = await get_document_status(
        StatusArguments(document="商业银行资本管理办法", version_hint="2005年"),
        None,
        _FakeSession(),  # type: ignore[arg-type]
        ctx4,
    )
    assert res4.get("error") == "VERSION_NOT_FOUND"
    assert res4["evidence"][0]["requested_version_found"] is False
