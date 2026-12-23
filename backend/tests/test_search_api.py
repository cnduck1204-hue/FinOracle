import asyncio
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

import app.rag.indexing as indexing
from app.api.dependencies import require_current_user
from app.db.base import Base
from app.db.engine import create_session_factory
from app.db.session import get_db
from app.main import app
from app.models import Document, DocumentChunk, DocumentVersion
from app.models.document import content_digest
from app.rag.indexing import VectorRecord
from app.rag.indexing.errors import (
    embedding_auth_failed,
    embedding_rejected,
    embedding_unavailable,
)
from app.rag.pipelines import create_pipelines, get_pipeline_registry
from app.rag.retrieval import RetrievedChunk
from tests.test_ingestion_api import enable_foreign_keys, make_user
from tests.worker_support import FakeEmbedding, MemoryVectorStore

URL = "/api/v1/search"


@pytest.fixture
def search(tmp_path):
    path = tmp_path / "search.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    event.listen(sync_engine, "connect", enable_foreign_keys)
    Base.metadata.create_all(sync_engine)
    store = MemoryVectorStore()
    ids = SimpleNamespace()
    next_chunk = iter(range(1, 100))

    def add(session, title, status, articles, **version_values):
        document = Document(title=title, issuer="国务院")
        session.add(document)
        session.flush()
        version = DocumentVersion(
            document_id=document.id,
            status=status,
            file_name="条例.pdf",
            file_type="pdf",
            size_bytes=1,
            sha256=uuid4().hex * 2,
            object_key="k",
            parse_options={},
            **version_values,
        )
        session.add(version)
        session.flush()
        chunk_ids = []
        for ordinal, (article, content) in enumerate(articles, 1):
            chunk = DocumentChunk(
                id=next(next_chunk),
                version_id=version.id,
                document_id=document.id,
                ordinal=ordinal,
                chapter="第一章 总则",
                article=article,
                content=content,
                content_sha256=content_digest(content),
                page_start=ordinal,
                page_end=ordinal,
                sources=["text"],
            )
            session.add(chunk)
            chunk_ids.append(chunk.id)
            text = f"{title} {article}\n{content}"
            store.upsert(
                [
                    VectorRecord(
                        chunk.id,
                        document.id,
                        version.id,
                        text,
                        [float(len(text)), 1.0, 0.0, 0.0],
                    )
                ]
            )
        return document, version, chunk_ids

    with Session(sync_engine, expire_on_commit=False) as session:
        ids.securities, ids.current, ids.current_chunks = add(
            session,
            "证券公司风险处置条例",
            "published",
            [
                ("第一条", "为了控制和化解证券公司风险，制定本条例。"),
                ("第六条", "发现证券公司存在重大风险隐患，可以进行专项检查。"),
            ],
            version_note="2023年第二次修订",
            published_date=date(2023, 7, 20),
            source_url="https://example.com/523",
        )
        session.add(
            DocumentVersion(
                document_id=ids.securities.id,
                status="archived",
                file_name="旧.pdf",
                file_type="pdf",
                size_bytes=1,
                sha256="a" * 64,
                object_key="k",
                parse_options={},
            )
        )
        session.flush()
        archived = session.query(DocumentVersion).filter_by(status="archived").one()
        store.upsert(
            [
                VectorRecord(
                    90, ids.securities.id, archived.id, "证券公司 旧版", [1, 1, 0, 0]
                )
            ]
        )
        ids.payment, _, ids.payment_chunks = add(
            session,
            "非银行支付机构监督管理条例",
            "published",
            [("第一条", "为了规范非银行支付机构行为，防范支付风险。")],
        )
        ids.draft, _, ids.draft_chunks = add(
            session, "证券登记结算办法", "ready", [("第一条", "证券登记结算。")]
        )
        session.commit()

    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool)
    event.listen(engine.sync_engine, "connect", enable_foreign_keys)
    sessions = create_session_factory(engine)
    embedding = FakeEmbedding()
    pipelines = create_pipelines(embedding, store)

    async def database():
        async with sessions() as session:
            yield session

    async def identity():
        return make_user("user")

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[require_current_user] = identity
    app.dependency_overrides[get_pipeline_registry] = lambda: pipelines
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield SimpleNamespace(
            client=client,
            ids=ids,
            store=store,
            embedding=embedding,
            pipelines=pipelines,
            db=lambda: Session(sync_engine, expire_on_commit=False),
        )
    finally:
        client.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
        asyncio.run(engine.dispose())
        sync_engine.dispose()


def test_search_requires_login():
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(URL, json={"query": "证券"})
    assert (response.status_code, response.json()["code"]) == (401, "AUTH_REQUIRED")


def test_results_cover_only_published_versions_with_citation_details(search):
    response = search.client.post(URL, json={"query": "证券公司风险"})

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert body["query"] == "证券公司风险"
    returned = [item["chunk_id"] for item in body["results"]]
    assert set(returned) <= {*search.ids.current_chunks, *search.ids.payment_chunks}
    assert set(search.ids.current_chunks) <= set(returned)
    assert not {90, *search.ids.draft_chunks} & set(returned)

    first = next(
        i for i in body["results"] if i["chunk_id"] == search.ids.current_chunks[1]
    )
    assert first["document"] == {
        "id": str(search.ids.securities.id),
        "title": "证券公司风险处置条例",
        "issuer": "国务院",
    }
    assert first["version"] == {
        "id": str(search.ids.current.id),
        "document_number": None,
        "version_note": "2023年第二次修订",
        "published_date": "2023-07-20",
        "effective_date": None,
        "expiry_date": None,
        "validity_status": "unknown",
        "source_url": "https://example.com/523",
    }
    assert (first["article"], first["chapter"], first["ordinal"]) == (
        "第六条",
        "第一章 总则",
        2,
    )
    assert (first["page_start"], first["page_end"]) == (2, 2)
    assert first["keyword_rank"] is not None and first["dense_rank"] is not None
    scores = [item["score"] for item in body["results"]]
    assert scores == sorted(scores, reverse=True)


def test_search_can_be_limited_to_selected_documents(search):
    response = search.client.post(
        URL,
        json={
            "query": "风险",
            "document_ids": [str(search.ids.payment.id)],
            "top_k": 5,
        },
    )
    assert [item["chunk_id"] for item in response.json()["results"]] == (
        search.ids.payment_chunks
    )

    unpublished = search.client.post(
        URL, json={"query": "证券", "document_ids": [str(search.ids.draft.id)]}
    )
    assert unpublished.json()["results"] == []
    assert search.embedding.batches == [["风险"]]


def test_top_k_limits_the_results(search):
    response = search.client.post(URL, json={"query": "证券公司风险", "top_k": 1})
    assert len(response.json()["results"]) == 1


def test_nothing_published_means_no_external_calls(search):
    with search.db() as session:
        for version in session.query(DocumentVersion):
            version.status = "archived"
        session.commit()
    search.store.unavailable = True

    response = search.client.post(URL, json={"query": "证券"})

    assert (response.status_code, response.json()["results"]) == (200, [])
    assert search.embedding.batches == []


@pytest.mark.parametrize(
    "body",
    [
        {"query": "   "},
        {"query": "x" * 1001},
        {"query": "证券", "top_k": 0},
        {"query": "证券", "top_k": 21},
        {"query": "证券", "document_ids": ["not-a-uuid"]},
        {"query": "证券", "document_ids": [str(uuid4()) for _ in range(201)]},
        {"query": "证券", "mode": "dense"},
    ],
)
def test_invalid_requests_are_rejected(search, body):
    response = search.client.post(URL, json=body)
    assert (response.status_code, response.json()["code"]) == (
        422,
        "REQUEST_VALIDATION_ERROR",
    )
    assert search.embedding.batches == []


@pytest.mark.parametrize("fail", ["embedding_auth", "embedding_down", "vector_store"])
def test_dependency_failures_become_search_unavailable(search, fail, caplog):
    if fail == "vector_store":
        search.store.unavailable = True
    else:
        search.embedding.fail_with = (
            embedding_auth_failed()
            if fail == "embedding_auth"
            else embedding_unavailable()
        )
    response = search.client.post(URL, json={"query": "证券"})
    assert (response.status_code, response.json()["code"]) == (
        503,
        "SEARCH_UNAVAILABLE",
    )
    assert "证券" not in caplog.text


def test_rejected_queries_keep_their_own_error(search):
    search.embedding.fail_with = embedding_rejected("向量化请求被拒绝（HTTP 400）")
    response = search.client.post(URL, json={"query": "证券"})
    assert (response.status_code, response.json()["code"]) == (
        422,
        "EMBEDDING_REJECTED",
    )


def test_chunks_withdrawn_during_retrieval_are_dropped(search, monkeypatch):
    kept = search.ids.payment_chunks[0]

    async def retrieve(
        query,
        *,
        version_ids,
        limit,
        page_units=None,
        graph_lookup=None,
        search_cache=None,
    ):
        return [RetrievedChunk(90, 0.5, 1, 0.9), RetrievedChunk(kept, 0.4, 2, 0.8)]

    monkeypatch.setattr(search.pipelines.default.retrieval, "retrieve", retrieve)
    response = search.client.post(URL, json={"query": "证券"})
    assert [item["chunk_id"] for item in response.json()["results"]] == [kept]


def test_query_embedding_client_is_closed_on_shutdown(monkeypatch):
    closed = []

    class Closing(FakeEmbedding):
        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(indexing, "create_embedding", Closing)
    indexing.get_query_embedding.cache_clear()
    try:
        asyncio.run(indexing.close_query_embedding())
        assert closed == []
        assert indexing.get_query_embedding() is indexing.get_query_embedding()
        asyncio.run(indexing.close_query_embedding())
        assert closed == [True]
    finally:
        indexing.get_query_embedding.cache_clear()


def test_search_api_returns_hit_match_and_scope(search):
    response = search.client.post(URL, json={"query": "证券公司风险隐患"})
    assert response.status_code == 200
    body = response.json()
    assert body["confidence"] is None
    assert body["coverage"]["document_count"] == len(
        {r["document"]["id"] for r in body["results"]}
    )
    assert body["coverage"]["unique_hit_count"] == len(body["results"])
    assert body["coverage"]["gaps"]
    assert body["results"]
    for item in body["results"]:
        assert item["confidence"] is not None
        assert 0 <= item["confidence"]["score"] <= 100
        assert item["confidence"]["level"] in {"high", "medium", "low"}
        assert item["confidence"]["reasons"]
        assert item["temporal_note"] == "时效待核对"


def test_search_api_empty_results_return_scope_gap(search):
    response = search.client.post(
        URL, json={"query": "证券", "document_ids": [str(uuid4())]}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["confidence"] is None
    assert body["coverage"]["unique_hit_count"] == 0
    assert body["coverage"]["gaps"] == ["当前范围内未返回条文"]


def test_compute_hit_confidence_distinguishes_channels_rerank_and_validity():
    from app.schemas.search import SearchDocument, SearchResult, SearchVersion
    from app.services.search import compute_hit_confidence

    def make_hit(**overrides) -> SearchResult:
        validity = overrides.pop("validity_status", "effective")
        defaults = {
            "chunk_id": 1,
            "score": 0.5,
            "dense_rank": 1,
            "dense_score": 0.85,
            "keyword_rank": 1,
            "keyword_score": 12.0,
            "document": SearchDocument(id=uuid4(), title="测试办法", issuer="监管机构"),
            "version": SearchVersion(
                id=uuid4(),
                document_number=None,
                version_note="2025年版",
                published_date=date(2025, 1, 1),
                effective_date=date(2025, 1, 1),
                validity_status=validity,
                source_url=None,
            ),
            "ordinal": 1,
            "chapter": "第一章",
            "section": "",
            "article": "第一条",
            "heading": "",
            "content": "测试条文内容",
            "page_start": 1,
            "page_end": 1,
        }
        defaults.update(overrides)
        return SearchResult(**defaults)

    dual_effective = make_hit()
    dual_conf = compute_hit_confidence(dual_effective)
    assert dual_conf.level == "high"
    assert dual_conf.score >= 85

    rerank_high = make_hit(
        rerank_rank=1, rerank_score=0.92, rerank_score_domain="probability"
    )
    rerank_conf = compute_hit_confidence(rerank_high)
    assert rerank_conf.level == "high"
    assert any("精排" in r for r in rerank_conf.reasons)

    graph_only = make_hit(
        dense_rank=None,
        dense_score=None,
        keyword_rank=None,
        keyword_score=None,
        graph_rank=1,
        graph_score=0.7,
        retrieval_source="graph_expand",
    )
    graph_conf = compute_hit_confidence(graph_only)
    assert graph_conf.score < dual_conf.score
    assert any("知识图谱" in r for r in graph_conf.reasons)

    repealed_hit = make_hit(validity_status="repealed")
    repealed_conf = compute_hit_confidence(repealed_hit)
    assert repealed_conf.score <= 69
    assert repealed_conf.level != "high"
    assert any("适用期间" in r for r in repealed_conf.reasons)

    # 库外弱相关双路命中（dense_score=0.58）不应因 effective + rank<=3 虚高为 high
    weak_dual = make_hit(dense_score=0.58, dense_rank=1, keyword_rank=3)
    weak_dual_conf = compute_hit_confidence(weak_dual, as_of=date(2026, 12, 13))
    assert weak_dual_conf.level == "low"
    assert weak_dual_conf.score < 55

    # 极低精排相关性（0.15）不应叠加双路/现行有效加分抬升至 medium
    weak_rerank = make_hit(
        rerank_rank=1, rerank_score=0.15, rerank_score_domain="probability"
    )
    weak_rerank_conf = compute_hit_confidence(weak_rerank, as_of=date(2026, 12, 13))
    assert weak_rerank_conf.level == "low"
    assert weak_rerank_conf.score < 55

    # 仅词面命中（未进语义前列）按低置信口径计分
    kw_only = make_hit(dense_rank=None, dense_score=None, keyword_rank=1)
    kw_only_conf = compute_hit_confidence(kw_only, as_of=date(2026, 12, 13))
    assert kw_only_conf.level == "low"

    # 登记生效日晚于基准日（2027-01-01 > 2026-12-13）的 unknown 新规应按未生效扣分封顶
    future_doc = make_hit(
        validity_status="unknown",
        version=SearchVersion(
            id=uuid4(),
            document_number=None,
            version_note="2026年发布",
            published_date=date(2026, 8, 20),
            effective_date=date(2027, 1, 1),
            validity_status="unknown",
            source_url=None,
        ),
    )
    future_conf = compute_hit_confidence(future_doc, as_of=date(2026, 12, 13))
    assert future_conf.score <= 78
    assert future_conf.level != "high"
    assert any("适用期间" in r for r in future_conf.reasons)

    # 口语/简称双路首位命中（d=1/0.65, k=1）应平滑落入 medium 而非断崖跌入 low
    colloquial_top1 = make_hit(dense_score=0.65, dense_rank=1, keyword_rank=1)
    colloquial_conf = compute_hit_confidence(colloquial_top1, as_of=date(2026, 12, 13))
    assert colloquial_conf.level == "medium"
    assert 60 <= colloquial_conf.score <= 79

    # 不能凭名次断言跨语言查询，并对低相关性做分段托底。
    cross_lingual = make_hit(
        dense_score=0.69,
        dense_rank=1,
        keyword_rank=2,
        rerank_rank=1,
        rerank_score=0.19,
        rerank_score_domain="probability",
    )
    cl_conf = compute_hit_confidence(cross_lingual, as_of=date(2026, 12, 13))
    assert cl_conf.level == "low"


def test_search_api_symbol_only_query_returns_empty_scope(search):
    response = search.client.post(URL, json={"query": "；。？！@#$%"})
    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["confidence"] is None
    assert body["coverage"]["document_count"] == 0
    assert "检索词" in body["coverage"]["gaps"][0]
    assert search.embedding.batches == []


def test_metadata_strips_glued_title_tail_before_doc_code():
    from app.rag.parsing.metadata import _extract_document_number

    header = "国务院办公厅关于加强监管防范风险\n促进私募投资基金高质量发展的指导意见国办函〔2026〕54 号"
    assert _extract_document_number(header) == "国办函〔2026〕54号"


def test_exact_locator_scoped_and_normalized(search):
    for q in ["证券公司风险处置条例 第6条", "《证券公司风险处置条例》第六条"]:
        data = search.client.post(URL, json={"query": q, "top_k": 1}).json()
        assert data["results"][0]["chunk_id"] == search.ids.current_chunks[1]
        scoped = search.client.post(
            URL, json={"query": q, "document_ids": [str(search.ids.payment.id)]}
        ).json()
        assert not any(
            x["chunk_id"] in search.ids.current_chunks for x in scoped["results"]
        )


def test_version_diff_matches_edition_years_in_note_and_flags_multiple_archived(
    tmp_path,
):
    from datetime import date
    from uuid import uuid4

    from app.agent.context import ChatContext
    from app.agent.version_diff import CompareVersionsArguments, compare_versions_tool
    from app.models.document import Document, DocumentChunk, DocumentVersion
    from app.rag import DEFAULT_INGEST
    from tests.worker_support import run_with_database

    async def scenario(env):
        doc_id = uuid4()
        async with env.sessions() as session, session.begin():
            session.add(Document(id=doc_id, title="测试办法"))
            await session.flush()
            for idx, (status, note, pub, text) in enumerate(
                [
                    (
                        "published",
                        "2025年修订版",
                        date(2025, 3, 1),
                        "第一条 新版正文。",
                    ),
                    ("archived", "旧版（2021年发布）", None, "第一条 旧版A。"),
                    ("archived", "补充归档（2021年修订）", None, "第一条 旧版B。"),
                ]
            ):
                ver = DocumentVersion(
                    id=uuid4(),
                    document_id=doc_id,
                    file_name=f"v{idx}.md",
                    file_type="md",
                    size_bytes=10,
                    sha256=str(idx) * 64,
                    object_key=f"k{idx}",
                    status=status,
                    version_note=note,
                    published_date=pub,
                    validity_status="effective"
                    if status == "published"
                    else "repealed",
                    chunk_count=1,
                    parse_options={},
                )
                session.add(ver)
                await session.flush()
                session.add(
                    DocumentChunk(
                        version_id=ver.id,
                        document_id=doc_id,
                        ingest=DEFAULT_INGEST,
                        ordinal=1,
                        chapter="",
                        section="",
                        article="第一条",
                        heading="",
                        part=1,
                        part_count=1,
                        content=text,
                        content_sha256=f"{idx}a" * 32,
                        sources=[],
                    )
                )
        async with env.sessions() as session:
            res = await compare_versions_tool(
                CompareVersionsArguments(document="测试办法"),
                None,
                session,
                ChatContext(),
                edition_years={"2021"},
            )
            assert res["error"] == "DOCUMENT_AMBIGUOUS"
            assert len(res["versions"]) == 2

    run_with_database(tmp_path, scenario)
