"""阶段二单测：条文级 Reranker、尚未生效时效硬约束、新旧版本条文对比及 Agent 工具。"""

import asyncio
import logging
from datetime import date
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.agent.citations import _version_statement
from app.agent.context import ChatContext
from app.agent.version_diff import CompareVersionsArguments, compare_versions_tool
from app.core.config import RerankSettings
from app.core.exceptions import AppException
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.rag import DEFAULT_INGEST
from app.rag.indexing import SearchHit, VectorRecord
from app.rag.pipelines import GRAPH_RERANK_PIPELINE, STRUCTURED_PIPELINE
from app.rag.retrieval.rerank import HttpReranker, RerankHit
from app.schemas.chat import ChatReference, ChatVersionReference
from app.schemas.search import SearchDocument, SearchRequest, SearchVersion
from app.services.search import search as search_service
from app.services.version_diff import (
    compare_document_versions,
    list_comparable_versions,
)
from tests.test_pipelines import make_registry
from tests.worker_support import run_with_database


def test_http_reranker_dashscope_and_generic_protocols():
    seen_requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        seen_requests.append((str(request.url), body))
        if "services/rerank/text-rerank" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "output": {
                        "results": [
                            {"index": 1, "relevance_score": 0.92},
                            {"index": 0, "relevance_score": 0.25},
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.88},
                    {"index": 1, "relevance_score": 0.41},
                ]
            },
        )

    transport = httpx.MockTransport(handler)

    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            # 1. DashScope 原生格式（自动复用 dashscope_api_key）
            ds_settings = RerankSettings(
                rerank_base_url="https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
                rerank_model="gte-rerank-v2",
                rerank_api_key=None,
                dashscope_api_key=SecretStr("test-key"),
            )
            assert ds_settings.configured is True
            ds = HttpReranker(ds_settings, client=client)
            hits = await ds.rerank(
                "资本充足率", ["无关条文", "核心一级资本充足率"], top_n=2
            )
            assert [(h.index, h.score) for h in hits] == [(1, 0.92), (0, 0.25)]

            # 2. 标准 /rerank 格式（本地 BGE-Reranker 无需 API Key）
            local_settings = RerankSettings(
                rerank_base_url="http://127.0.0.1:8088",
                rerank_model="BAAI/bge-reranker-v2-m3",
                rerank_api_key=None,
                dashscope_api_key=None,
            )
            assert local_settings.configured is True
            local = HttpReranker(local_settings, client=client)
            hits2 = await local.rerank("资本充足率", ["条文A", "条文B"], top_n=2)
            assert [(h.index, h.score) for h in hits2] == [(0, 0.88), (1, 0.41)]

    asyncio.run(run())
    assert seen_requests[0][0].endswith("/text-rerank")
    assert seen_requests[1][0] == "http://127.0.0.1:8088/rerank"


class _FakeReranker:
    configured = True
    model_id = "fake-reranker"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, list[str], int]] = []

    async def rerank(self, query, documents, *, top_n):
        self.calls.append((query, list(documents), top_n))
        if self.fail:
            raise httpx.ConnectError("rerank service unreachable")
        # 故意把最后一条排到第一，验证精排确实重排了候选
        ranked = [
            RerankHit(index=idx, score=0.95 - rank * 0.1)
            for rank, idx in enumerate(reversed(range(len(documents))))
        ]
        return ranked[:top_n]


def test_search_with_reranker_and_graceful_fallback(tmp_path, caplog):
    async def scenario(env):
        doc_id, ver_id = uuid4(), uuid4()
        async with env.sessions() as session, session.begin():
            session.add(Document(id=doc_id, title="测试办法"))
            await session.flush()
            session.add(
                DocumentVersion(
                    id=ver_id,
                    document_id=doc_id,
                    file_name="a.md",
                    file_type="md",
                    size_bytes=10,
                    sha256="a" * 64,
                    object_key="k1",
                    status="published",
                    validity_status="effective",
                    parse_options={},
                )
            )
            await session.flush()
            c1 = DocumentChunk(
                version_id=ver_id,
                document_id=doc_id,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第一条",
                heading="",
                part=1,
                part_count=1,
                content="第一条一般规定。",
                content_sha256="1" * 64,
                sources=[],
            )
            c2 = DocumentChunk(
                version_id=ver_id,
                document_id=doc_id,
                ingest=DEFAULT_INGEST,
                ordinal=2,
                chapter="",
                section="",
                article="第二条",
                heading="",
                part=1,
                part_count=1,
                content="第二条核心资本充足率要求。",
                content_sha256="2" * 64,
                sources=[],
            )
            session.add_all([c1, c2])
            await session.flush()
            c1_id, c2_id = c1.id, c2.id

        fakes = make_registry()
        fakes.store.upsert(
            [
                VectorRecord(
                    chunk_id=c1_id,
                    version_id=ver_id,
                    document_id=doc_id,
                    text="核心资本充足率 第一条一般规定",
                    vector=[1.0, 0.0, 0.0, 0.0],
                ),
                VectorRecord(
                    chunk_id=c2_id,
                    version_id=ver_id,
                    document_id=doc_id,
                    text="核心资本充足率 第二条核心资本充足率要求",
                    vector=[0.5, 0.5, 0.0, 0.0],
                ),
            ]
        )
        # 固定一阶段返回顺序为 [c1_id, c2_id]，以便验证精排翻盘与失败降级
        fakes.store.search_dense = lambda vec, *, version_ids, limit: [
            SearchHit(c1_id, 0.9),
            SearchHit(c2_id, 0.7),
        ][:limit]
        fakes.store.search_keywords = lambda q, *, version_ids, limit: [
            SearchHit(c1_id, 8.0),
            SearchHit(c2_id, 5.0),
        ][:limit]

        # 1. 正常精排：c2 被翻盘到第 1，且记录 rerank_rank 与 rerank_ms
        reranker = _FakeReranker()
        with caplog.at_level(logging.INFO):
            async with env.sessions() as session:
                res = await search_service(
                    SearchRequest(
                        query="核心资本充足率",
                        pipeline=STRUCTURED_PIPELINE,
                        rerank=True,
                        top_k=2,
                    ),
                    session,
                    fakes.registry,
                    reranker=reranker,
                )
        assert [r.chunk_id for r in res.results] == [c2_id, c1_id]
        assert res.results[0].rerank_rank == 1
        assert res.results[0].rerank_score == pytest.approx(0.95)
        assert "rerank_ms=" in caplog.text

        # 2. 精排服务不可用时优雅降级为原始顺序（c1 在前）
        failing = _FakeReranker(fail=True)
        async with env.sessions() as session:
            fallback = await search_service(
                SearchRequest(
                    query="核心资本充足率",
                    pipeline=STRUCTURED_PIPELINE,
                    rerank=True,
                    top_k=2,
                ),
                session,
                fakes.registry,
                reranker=failing,
            )
        assert [r.chunk_id for r in fallback.results] == [c1_id, c2_id]
        assert fallback.results[0].rerank_rank is None

    run_with_database(tmp_path, scenario)


def test_not_yet_effective_filtering_and_warnings(tmp_path):
    async def scenario(env):
        eff_doc, eff_ver = uuid4(), uuid4()
        fut_doc, fut_ver = uuid4(), uuid4()
        async with env.sessions() as session, session.begin():
            session.add_all(
                [
                    Document(id=eff_doc, title="现行有效办法"),
                    Document(id=fut_doc, title="未来生效新规"),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    DocumentVersion(
                        id=eff_ver,
                        document_id=eff_doc,
                        file_name="e.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="e" * 64,
                        object_key="ke",
                        status="published",
                        validity_status="effective",
                        effective_date=date(2024, 1, 1),
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=fut_ver,
                        document_id=fut_doc,
                        file_name="f.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="f" * 64,
                        object_key="kf",
                        status="published",
                        validity_status="not_yet_effective",
                        effective_date=date(2027, 7, 1),
                        parse_options={},
                    ),
                ]
            )
            await session.flush()
            ce = DocumentChunk(
                version_id=eff_ver,
                document_id=eff_doc,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第一条",
                heading="",
                part=1,
                part_count=1,
                content="现行有效规定内容。",
                content_sha256="3" * 64,
                sources=[],
            )
            cf = DocumentChunk(
                version_id=fut_ver,
                document_id=fut_doc,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第一条",
                heading="",
                part=1,
                part_count=1,
                content="未来生效新规内容。",
                content_sha256="4" * 64,
                sources=[],
            )
            session.add_all([ce, cf])
            await session.flush()
            ce_id, cf_id = ce.id, cf.id

        fakes = make_registry()
        by_ver = {eff_ver: SearchHit(ce_id, 0.8), fut_ver: SearchHit(cf_id, 0.9)}
        fakes.store.search_dense = lambda vec, *, version_ids, limit: [
            by_ver[v] for v in version_ids if v in by_ver
        ][:limit]
        fakes.store.search_keywords = lambda q, *, version_ids, limit: [
            by_ver[v] for v in version_ids if v in by_ver
        ][:limit]

        # 显式过滤尚未生效制度
        async with env.sessions() as session:
            filtered = await search_service(
                SearchRequest(
                    query="规定内容",
                    pipeline=STRUCTURED_PIPELINE,
                    include_not_yet_effective=False,
                ),
                session,
                fakes.registry,
            )
        assert [r.chunk_id for r in filtered.results] == [ce_id]

    run_with_database(tmp_path, scenario)

    # 验证 ChatContext 与 _version_statement 对 not_yet_effective 显式提示预计生效日
    fut_ref = ChatReference(
        chunk_id=999,
        document=SearchDocument(id=uuid4(), title="未来新规", issuer="证监会"),
        version=SearchVersion(
            id=uuid4(),
            document_number=None,
            version_note="2027年版",
            published_date=date(2026, 12, 1),
            effective_date=date(2027, 7, 1),
            validity_status="not_yet_effective",
            source_url=None,
        ),
        ordinal=1,
        chapter="",
        section="",
        article="第一条",
        heading="",
        content="本办法自2027年7月1日起施行。",
        page_start=None,
        page_end=None,
    )
    ctx = ChatContext()
    ev = ctx.add_evidence([fut_ref])
    assert "validity_warning" in ev[0]
    assert "2027-07-01" in ev[0]["validity_warning"]

    stmt = _version_statement(
        ChatVersionReference(
            document=fut_ref.document,
            version={**fut_ref.version.model_dump(), "validity_checked_at": None},
        ),
        requested_version_found=True,
    )
    assert "预计生效日为 2027-07-01" in stmt
    assert "尚未生效" in stmt


def test_version_diff_service_and_agent_tool(tmp_path):
    async def scenario(env):
        doc_id = uuid4()
        old_ver_id, new_ver_id = uuid4(), uuid4()
        async with env.sessions() as session, session.begin():
            session.add(Document(id=doc_id, title="上市公司信息披露管理办法"))
            await session.flush()
            session.add_all(
                [
                    DocumentVersion(
                        id=old_ver_id,
                        document_id=doc_id,
                        file_name="2021.md",
                        file_type="md",
                        size_bytes=100,
                        sha256="1" * 64,
                        object_key="kold",
                        status="archived",
                        version_note="2021年发布",
                        validity_status="amended",
                        chunk_count=3,
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=new_ver_id,
                        document_id=doc_id,
                        file_name="2025.pdf",
                        file_type="pdf",
                        size_bytes=120,
                        sha256="2" * 64,
                        object_key="knew",
                        status="published",
                        version_note="2025年修订",
                        validity_status="effective",
                        effective_date=date(2025, 7, 1),
                        chunk_count=3,
                        parse_options={},
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    # 旧版：第一条（不变，含空格差异）、第二条（修订）、第三条（删除）
                    DocumentChunk(
                        version_id=old_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=1,
                        chapter="第一章",
                        section="",
                        article="第一条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="为了规范信息披露行为，制定本办法。",
                        content_sha256="a1" * 32,
                        sources=[],
                    ),
                    DocumentChunk(
                        version_id=old_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=2,
                        chapter="第一章",
                        section="",
                        article="第二条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="信息披露义务人应当及时履行披露义务。",
                        content_sha256="a2" * 32,
                        sources=[],
                    ),
                    DocumentChunk(
                        version_id=old_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=3,
                        chapter="第一章",
                        section="",
                        article="第三条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="旧版第三条已删除内容。",
                        content_sha256="a3" * 32,
                        sources=[],
                    ),
                    # 新版：第一条（仅空白差异应判为 unchanged）、第二条（修订）、第四条（新增）
                    DocumentChunk(
                        version_id=new_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=1,
                        chapter="第一章",
                        section="",
                        article="第一条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="为了规范信息披露行为，\n制定本办法。",
                        content_sha256="b1" * 32,
                        sources=[],
                    ),
                    DocumentChunk(
                        version_id=new_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=2,
                        chapter="第一章",
                        section="",
                        article="第二条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="信息披露义务人应当真实、准确、完整、及时履行披露义务。",
                        content_sha256="b2" * 32,
                        sources=[],
                    ),
                    DocumentChunk(
                        version_id=new_ver_id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=3,
                        chapter="第一章",
                        section="",
                        article="第四条",
                        heading="",
                        part=1,
                        part_count=1,
                        content="新版新增可持续发展信息披露要求。",
                        content_sha256="b4" * 32,
                        sources=[],
                    ),
                ]
            )

        async with env.sessions() as session:
            versions = await list_comparable_versions(doc_id, session)
        assert len(versions.items) == 2
        assert versions.items[0].status == "published"

        async with env.sessions() as session:
            diff = await compare_document_versions(doc_id, session)
        assert diff.summary.total_base == 3
        assert diff.summary.total_target == 3
        assert diff.summary.unchanged_count == 1
        assert diff.summary.modified_count == 1
        assert diff.summary.removed_count == 1
        assert diff.summary.added_count == 1
        assert [(it.article, it.change_type) for it in diff.items] == [
            ("第二条", "modified"),
            ("第三条", "removed"),
            ("第四条", "added"),
        ]

        async with env.sessions() as session:
            selected = await compare_versions_tool(
                CompareVersionsArguments(document="上市公司信息披露管理办法", limit=2),
                None,
                session,
                ChatContext(),
                question="比较第1条、第三条与第99条",
            )
        assert [(c["article"], c["change_type"]) for c in selected["changes"]] == [
            ("第一条", "unchanged"),
            ("第三条", "removed"),
        ]
        assert [c["article"] for c in selected["widget"]["items"]] == ["第三条"]
        assert selected["changes"][1]["base_content"]
        assert selected["missing_articles"] == ["第99条"]

        from app.agent.verified_lookup import verified_lookup
        from app.schemas.chat import ChatRequest

        async with env.sessions() as session:
            events = [
                event
                async for event in verified_lookup(
                    ChatRequest(
                        question="对比《上市公司信息披露管理办法》新旧版第1条、第三条和第4条的变化"
                    ),
                    session,
                    ChatContext(),
                    {"tools": []},
                    1,
                )
            ]
        answer = events[-1]
        assert answer.status == "answered"
        assert "内容未变" in answer.answer and "新版删除该条号" in answer.answer
        assert "新版新增该条号" in answer.answer
        assert answer.citations

        # Agent 工具调用验证
        ctx = ChatContext()
        async with env.sessions() as session:
            tool_res = await compare_versions_tool(
                CompareVersionsArguments(document="上市公司信息披露管理办法"),
                None,
                session,
                ctx,
            )
        assert tool_res["total_changes"] == 3
        assert tool_res["version_evidence_id"] == "v1"
        assert "v1" in ctx.version_evidence
        # Per-article chunk evidence is attached for modified/added articles (not removed)
        by_art = {c["article"]: c for c in tool_res["changes"]}
        assert isinstance(by_art["第二条"].get("evidence_id"), int)
        assert isinstance(by_art["第四条"].get("evidence_id"), int)
        assert "evidence_id" not in by_art["第三条"]
        assert len(tool_res["evidence"]) == 3  # 1 version_evidence + 2 chunk evidences
        widget = tool_res["widget"]
        assert widget["document"] == "上市公司信息披露管理办法"
        assert widget["summary"]["modified"] == 1
        assert widget["summary"]["added"] == 1
        assert widget["summary"]["removed"] == 1
        assert len(widget["items"]) == 3
        assert any(
            item["article"] == "第二条" and "old_text" in item and "new_text" in item
            for item in widget["items"]
        )

        # 无历史版本时返回 409 VERSION_DIFF_UNAVAILABLE
        solo_doc, solo_ver = uuid4(), uuid4()
        async with env.sessions() as session, session.begin():
            session.add(Document(id=solo_doc, title="单版本办法"))
            await session.flush()
            session.add(
                DocumentVersion(
                    id=solo_ver,
                    document_id=solo_doc,
                    file_name="s.md",
                    file_type="md",
                    size_bytes=10,
                    sha256="9" * 64,
                    object_key="ks",
                    status="published",
                    chunk_count=1,
                    parse_options={},
                )
            )
        async with env.sessions() as session:
            with pytest.raises(AppException) as err:
                await compare_document_versions(solo_doc, session)
        assert err.value.code == "VERSION_DIFF_UNAVAILABLE"

    run_with_database(tmp_path, scenario)


def test_graph_rerank_pipeline_registered():
    fakes = make_registry()
    p = fakes.registry.get(GRAPH_RERANK_PIPELINE)
    assert p.name == GRAPH_RERANK_PIPELINE
    assert p.ingest is fakes.registry.get(STRUCTURED_PIPELINE).ingest
