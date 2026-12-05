"""阶段三单测：两层 Redis 缓存（Query Embedding + 版本绑定检索结果）、分阶段 Trace 日志、弹性预算配置。"""

import asyncio
import logging
from uuid import uuid4

from redis.exceptions import ConnectionError as RedisConnectionError

from app.cache.search_cache import SearchCache, normalize_cache_query
from app.core.config import ChatSettings, SearchCacheSettings
from app.models.document import Document, DocumentChunk, DocumentVersion
from app.rag import DEFAULT_INGEST
from app.rag.indexing import SearchHit
from app.rag.pipelines import STRUCTURED_PIPELINE
from app.schemas.search import SearchRequest, SearchResponse
from app.services.search import search as search_service
from tests.test_pipelines import make_registry
from tests.worker_support import run_with_database


class _MemoryAsyncRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.data: dict[str, str] = {}

    async def get(self, key: str):
        if self.fail:
            raise RedisConnectionError("redis down")
        return self.data.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None):
        if self.fail:
            raise RedisConnectionError("redis down")
        self.data[key] = value

    async def incr(self, key: str) -> int:
        if self.fail:
            raise RedisConnectionError("redis down")
        val = int(self.data.get(key, "0")) + 1
        self.data[key] = str(val)
        return val


def test_query_embedding_cache_and_graceful_redis_failure():
    redis = _MemoryAsyncRedis()
    cache = SearchCache(redis, SearchCacheSettings(search_cache_enabled=True))

    async def run():
        assert (
            normalize_cache_query("  商业银行\n\t资本充足率  ") == "商业银行 资本充足率"
        )
        assert await cache.get_embedding("m1:4", "商业银行 资本充足率") is None
        await cache.set_embedding(
            "m1:4", "  商业银行   资本充足率 ", [0.1, 0.2, 0.3, 0.4]
        )
        # 规范化后等价查询直接命中
        hit = await cache.get_embedding("m1:4", "商业银行 资本充足率")
        assert hit == [0.1, 0.2, 0.3, 0.4]
        # 不同模型隔离
        assert await cache.get_embedding("m2:4", "商业银行 资本充足率") is None

        # Redis 故障时静默降级不抛错
        redis.fail = True
        assert await cache.get_embedding("m1:4", "商业银行 资本充足率") is None
        await cache.set_embedding("m1:4", "新查询", [1.0, 2.0])
        assert await cache.bump_kb_version() is None

    asyncio.run(run())


def test_search_result_cache_invalidation_and_stage_trace_logs(tmp_path, caplog):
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
            chunk = DocumentChunk(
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
                content="商业银行核心一级资本充足率不得低于百分之五。",
                content_sha256="1" * 64,
                sources=[],
            )
            session.add(chunk)
            await session.flush()
            chunk_id = chunk.id

        fakes = make_registry()
        dense_calls = 0

        def fake_dense(vec, *, version_ids, limit):
            nonlocal dense_calls
            dense_calls += 1
            return [SearchHit(chunk_id, 0.9)]

        fakes.store.search_dense = fake_dense
        fakes.store.search_keywords = lambda q, *, version_ids, limit: [
            SearchHit(chunk_id, 8.0)
        ]

        redis = _MemoryAsyncRedis()
        cache = SearchCache(redis, SearchCacheSettings(search_cache_enabled=True))
        req = SearchRequest(query="核心一级资本充足率", pipeline=STRUCTURED_PIPELINE)

        with caplog.at_level(logging.INFO):
            # 1. 首次冷查询：未命中缓存，记录完整分阶段耗时字段
            async with env.sessions() as session:
                res1 = await search_service(req, session, fakes.registry, cache=cache)
            assert len(res1.results) == 1
            assert dense_calls == 1
            assert "cache_hit=false" in caplog.text
            assert "embed_ms=" in caplog.text
            assert "dense_ms=" in caplog.text
            assert "keyword_ms=" in caplog.text
            assert "graph_expand_ms=" in caplog.text
            assert "rerank_ms=" in caplog.text

            # 2. 二次热查询（带多余空格）：命中检索结果缓存，不触发底层向量检索
            caplog.clear()
            async with env.sessions() as session:
                res2 = await search_service(
                    SearchRequest(
                        query="  核心一级资本充足率  ", pipeline=STRUCTURED_PIPELINE
                    ),
                    session,
                    fakes.registry,
                    cache=cache,
                )
            assert [r.chunk_id for r in res2.results] == [chunk_id]
            assert dense_calls == 1
            assert "cache_hit=true" in caplog.text

            # 3. 发布/下架触发版本号递增：旧缓存立即失效，重新执行检索
            await cache.bump_kb_version()
            async with env.sessions() as session:
                res3 = await search_service(req, session, fakes.registry, cache=cache)
            assert [r.chunk_id for r in res3.results] == [chunk_id]
            assert dense_calls == 2

    run_with_database(tmp_path, scenario)


def test_elastic_chat_settings_allow_longer_timeout_and_budget():
    settings = ChatSettings(
        chat_timeout_seconds=45,
        chat_max_tool_executions=8,
        chat_max_model_calls=10,
    )
    assert settings.chat_timeout_seconds == 45
    assert settings.chat_max_tool_executions == 8
    assert settings.chat_max_model_calls == 10


def test_search_cache_serialization_roundtrip():
    redis = _MemoryAsyncRedis()
    cache = SearchCache(redis, SearchCacheSettings(search_cache_enabled=True))
    resp = SearchResponse(query="test", pipeline=STRUCTURED_PIPELINE, results=[])

    async def run():
        key = cache.search_key(
            1,
            pipeline=STRUCTURED_PIPELINE,
            query="test",
            version_ids=[uuid4()],
            top_k=5,
            include_repealed=False,
            include_not_yet_effective=True,
            validity_status=None,
            use_rerank=False,
        )
        await cache.set_search(key, resp)
        loaded = await cache.get_search(key)
        assert loaded == resp

    asyncio.run(run())
