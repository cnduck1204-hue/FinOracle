"""任务 3 边界测试：现行法规检索生效日边界、跨午夜缓存、冲突标注与历史证据复用。"""

from datetime import date
from uuid import uuid4

from app.agent.citations import (
    _version_statement,
    reference_from_chunk,
    reference_from_version,
)
from app.agent.context import ChatContext
from app.agent.tools import SearchArguments
from app.cache.search_cache import SearchCache
from app.core.config import SearchCacheSettings
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.models.graph import DocumentRelation
from app.rag import DEFAULT_INGEST
from app.rag.indexing import SearchHit
from app.rag.pipelines import GRAPH_HYBRID_PIPELINE
from app.repositories.documents import DocumentVersionRepository
from app.schemas.search import SearchRequest
from app.services.search import search as search_service
from tests.test_phase3_perf_and_cache import _MemoryAsyncRedis
from tests.test_pipelines import make_registry
from tests.worker_support import run_with_database


def _make_version(
    doc_id,
    *,
    validity_status: str,
    effective_date: date | None,
    suffix: str,
) -> DocumentVersion:
    return DocumentVersion(
        id=uuid4(),
        document_id=doc_id,
        file_name=f"{suffix}.md",
        file_type="md",
        size_bytes=10,
        sha256=(suffix[0] * 64)[:64],
        object_key=f"k_{suffix}",
        status="published",
        validity_status=validity_status,
        effective_date=effective_date,
        parse_options={},
    )


def test_published_ids_effective_date_boundary_and_conflicts(tmp_path):
    async def scenario(env):
        as_of = date(2026, 6, 1)
        docs = {}
        vers = {}
        specs = [
            ("day_before", "effective", date(2026, 6, 2)),
            ("same_day", "effective", date(2026, 6, 1)),
            ("unknown_date", "unknown", None),
            ("conflict_future", "effective", date(2026, 7, 1)),
            ("conflict_past_nye", "not_yet_effective", date(2026, 5, 1)),
            ("future_nye", "not_yet_effective", date(2026, 8, 1)),
            ("repealed", "repealed", date(2020, 1, 1)),
        ]
        async with env.sessions() as session, session.begin():
            for name, vstatus, eff in specs:
                doc_id = uuid4()
                doc = Document(id=doc_id, title=f"办法_{name}")
                session.add(doc)
                await session.flush()
                ver = _make_version(
                    doc_id, validity_status=vstatus, effective_date=eff, suffix=name
                )
                session.add(ver)
                docs[name] = doc
                vers[name] = ver.id

        async with env.sessions() as session:
            repo = DocumentVersionRepository(session)
            # 现行口径（include_not_yet_effective=False, include_repealed=False）
            current = set(
                await repo.published_ids(
                    include_repealed=False,
                    include_not_yet_effective=False,
                    as_of=as_of,
                )
            )
            assert vers["same_day"] in current
            assert vers["unknown_date"] in current
            # 生效日前一天、未来冲突、登记仍未生效（即使日期已过）、已废止均被排除
            assert vers["day_before"] not in current
            assert vers["conflict_future"] not in current
            assert vers["conflict_past_nye"] not in current
            assert vers["future_nye"] not in current
            assert vers["repealed"] not in current

            # 次日（2026-06-02）：day_before 正式生效并纳入
            next_day = set(
                await repo.published_ids(
                    include_repealed=False,
                    include_not_yet_effective=False,
                    as_of=date(2026, 6, 2),
                )
            )
            assert vers["day_before"] in next_day
            assert vers["conflict_past_nye"] not in next_day

            # 显式查询未来新规（include_not_yet_effective=True）
            with_future = set(
                await repo.published_ids(
                    include_repealed=False,
                    include_not_yet_effective=True,
                    as_of=as_of,
                )
            )
            assert vers["future_nye"] in with_future
            assert vers["day_before"] in with_future
            assert vers["repealed"] not in with_future

    run_with_database(tmp_path, scenario)


def test_cross_midnight_cache_and_graph_expansion_same_version_scope(tmp_path):
    async def scenario(env):
        doc_cur, doc_fut = uuid4(), uuid4()
        ver_cur = _make_version(
            doc_cur,
            validity_status="effective",
            effective_date=date(2026, 1, 1),
            suffix="a1",
        )
        ver_fut = _make_version(
            doc_fut,
            validity_status="effective",
            effective_date=date(2026, 6, 2),
            suffix="b2",
        )
        async with env.sessions() as session, session.begin():
            session.add_all(
                [
                    Document(id=doc_cur, title="现行办法"),
                    Document(id=doc_fut, title="次日生效新规"),
                ]
            )
            await session.flush()
            session.add_all([ver_cur, ver_fut])
            await session.flush()
            c_cur = DocumentChunk(
                version_id=ver_cur.id,
                document_id=doc_cur,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第一条",
                heading="",
                part=1,
                part_count=1,
                content="现行资本管理规定。",
                content_sha256="1" * 64,
                sources=[],
            )
            c_fut = DocumentChunk(
                version_id=ver_fut.id,
                document_id=doc_fut,
                ingest=DEFAULT_INGEST,
                ordinal=1,
                chapter="",
                section="",
                article="第一条",
                heading="",
                part=1,
                part_count=1,
                content="次日生效新规资本管理规定。",
                content_sha256="2" * 64,
                sources=[],
            )
            session.add_all([c_cur, c_fut])
            await session.flush()
            session.add(
                DocumentRelation(
                    source_version_id=ver_cur.id,
                    source_document_id=doc_cur,
                    target_document_id=doc_fut,
                    target_title="次日生效新规",
                    target_key="次日生效新规",
                    relation_type="cites",
                    method="rule",
                    confidence=100,
                    review_status="confirmed",
                )
            )
            await session.flush()
            cid_cur, cid_fut = c_cur.id, c_fut.id

        fakes = make_registry()
        embed_calls = 0
        dense_calls = 0
        orig_embed = fakes.embedding.embed_query

        async def counting_embed(text: str):
            nonlocal embed_calls
            embed_calls += 1
            return await orig_embed(text)

        def fake_dense(vec, *, version_ids, limit):
            nonlocal dense_calls
            dense_calls += 1
            hits = []
            if ver_cur.id in version_ids:
                hits.append(SearchHit(cid_cur, 0.9))
            if ver_fut.id in version_ids:
                hits.append(SearchHit(cid_fut, 0.85))
            return hits[:limit]

        def fake_kw(q, *, version_ids, limit):
            return fake_dense([], version_ids=version_ids, limit=limit)

        fakes.embedding.embed_query = counting_embed
        fakes.store.search_dense = fake_dense
        fakes.store.search_keywords = fake_kw

        redis = _MemoryAsyncRedis()
        cache = SearchCache(redis, SearchCacheSettings(search_cache_enabled=True))
        req = SearchRequest(
            query="资本管理规定",
            pipeline=GRAPH_HYBRID_PIPELINE,
            include_not_yet_effective=False,
        )

        # 2026-06-01：图谱一跳指向次日生效新规，但受同一可见版本集约束，不得泄漏
        async with env.sessions() as session:
            r1 = await search_service(
                req, session, fakes.registry, cache=cache, as_of=date(2026, 6, 1)
            )
        assert [r.chunk_id for r in r1.results] == [cid_cur]
        assert embed_calls == 1

        # 跨午夜到 2026-06-02：不复用前一天结果缓存，但复用 Query Embedding 缓存
        async with env.sessions() as session:
            r2 = await search_service(
                req, session, fakes.registry, cache=cache, as_of=date(2026, 6, 2)
            )
        assert {r.chunk_id for r in r2.results} == {cid_cur, cid_fut}
        assert embed_calls == 1
        assert dense_calls > 1

        # 同天再次查询：命中结果缓存
        prev_dense = dense_calls
        async with env.sessions() as session:
            r3 = await search_service(
                req, session, fakes.registry, cache=cache, as_of=date(2026, 6, 2)
            )
        assert [r.chunk_id for r in r3.results] == [r.chunk_id for r in r2.results]
        assert dense_calls == prev_dense

    run_with_database(tmp_path, scenario)


def test_agent_defaults_and_conflict_warnings():
    assert SearchArguments(query="资本充足率").include_not_yet_effective is False

    as_of = date(2026, 6, 1)
    ctx = ChatContext(as_of=as_of)
    doc = Document(id=uuid4(), title="测试新规")
    ver_conflict = DocumentVersion(
        id=uuid4(),
        document_id=doc.id,
        file_name="x.md",
        file_type="md",
        size_bytes=10,
        sha256="x" * 64,
        object_key="kx",
        status="published",
        validity_status="effective",
        effective_date=date(2026, 7, 1),
        parse_options={},
    )
    chunk = DocumentChunk(
        id=101,
        version_id=ver_conflict.id,
        document_id=doc.id,
        ingest=DEFAULT_INGEST,
        ordinal=1,
        chapter="",
        section="",
        article="第一条",
        heading="",
        part=1,
        part_count=1,
        content="未来生效条款。",
        content_sha256="3" * 64,
        sources=[],
    )
    ev = ctx.add_evidence([reference_from_chunk(chunk, ver_conflict, doc)])
    assert ev[0]["date_status_conflict"] is True
    assert "冲突" in ev[0]["validity_warning"]

    vref = reference_from_version(ver_conflict, doc)
    vev = ctx.add_version_evidence(vref, requested_version_found=True)
    assert vev["date_status_conflict"] is True
    stmt = _version_statement(vref, requested_version_found=True, as_of=as_of)
    assert "与登记状态存在冲突" in stmt
    assert "不可作为现行有效依据" in stmt
