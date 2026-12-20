"""混合检索：稠密向量与 BM25 关键词两路检索，用倒数排名融合（RRF）合并。

两路分数量纲不同（余弦相似度与 BM25），融合只看名次；保留每路的名次与原始分数，
供评测、调参以及后续判断依据是否充分。只在调用方给出的版本（已发布版本）中检索。
"""

import asyncio
import time
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID

from app.cache.search_cache import SearchCache, get_search_cache
from app.rag.indexing import EmbeddingProvider, SearchHit, VectorStore
from app.rag.models import GraphLookup, PageUnits


@dataclass(slots=True)
class RetrievalTrace:
    """单次检索请求的分阶段耗时与缓存命中埋点（由 ContextVar 传递，不侵入返回类型）。"""

    embed_ms: float = 0.0
    dense_ms: float = 0.0
    keyword_ms: float = 0.0
    graph_lookup_ms: float = 0.0
    graph_expand_ms: float = 0.0
    embed_cache_hit: bool = False
    started: float = field(default_factory=time.perf_counter)
    spans: dict[str, dict[str, float]] = field(default_factory=dict)

    def finish(self, name: str, start: float) -> float:
        """Offsets share one search-local origin. Overlapping spans are not additive."""
        end = time.perf_counter()
        self.spans[name] = {
            "start_ms": round((start - self.started) * 1000, 2),
            "end_ms": round((end - self.started) * 1000, 2),
        }
        return (end - start) * 1000


_CURRENT_TRACE: ContextVar[RetrievalTrace | None] = ContextVar(
    "finoracle_retrieval_trace", default=None
)


def current_retrieval_trace() -> RetrievalTrace | None:
    return _CURRENT_TRACE.get()


def bind_retrieval_trace(trace: RetrievalTrace | None):
    return _CURRENT_TRACE.set(trace)


def reset_retrieval_trace(token) -> None:
    _CURRENT_TRACE.reset(token)


# 每路检索的候选数与 RRF 常数 k（常用值 60）；属于算法参数，随代码调整与测试
CANDIDATES_PER_PATH = 30
RRF_K = 60


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: int
    # RRF 融合分数：各路 1 / (k + 名次) 之和，名次从 1 起
    score: float
    dense_rank: int | None = None
    dense_score: float | None = None
    keyword_rank: int | None = None
    keyword_score: float | None = None
    visual_rank: int | None = None
    visual_score: float | None = None
    graph_rank: int | None = None
    graph_score: float | None = None
    retrieval_source: str = "primary"
    relation_type: str | None = None
    seed_chunk_id: int | None = None


def reciprocal_rank_fusion(
    dense: Sequence[SearchHit],
    keywords: Sequence[SearchHit],
    *,
    limit: int,
    k: int = RRF_K,
    visual: Sequence[SearchHit] = (),
) -> list[RetrievedChunk]:
    """按 RRF 合并各路结果；同分时名次更靠前者优先，再按切片 ID 稳定排序。"""
    entries: dict[int, dict] = {}
    for path, hits in (("dense", dense), ("keyword", keywords), ("visual", visual)):
        for rank, hit in enumerate(hits, start=1):
            entry = entries.setdefault(hit.chunk_id, {"score": 0.0})
            if f"{path}_rank" in entry:
                continue
            entry["score"] += 1 / (k + rank)
            entry[f"{path}_rank"] = rank
            entry[f"{path}_score"] = hit.score
    fused = [
        RetrievedChunk(chunk_id=chunk_id, **entry)
        for chunk_id, entry in entries.items()
    ]

    def best_rank(item: RetrievedChunk) -> int:
        ranks = [
            rank
            for rank in (item.dense_rank, item.keyword_rank, item.visual_rank)
            if rank is not None
        ]
        return min(ranks)

    fused.sort(key=lambda item: (-item.score, best_rank(item), item.chunk_id))
    return fused[:limit]


class HybridRetriever:
    """检索部分的基础实现：稠密向量与 BM25 关键词两路融合。"""

    requires = frozenset({"dense", "keyword"})

    def __init__(
        self,
        embedding: EmbeddingProvider,
        store: VectorStore,
        *,
        candidates: int = CANDIDATES_PER_PATH,
        rrf_k: int = RRF_K,
    ) -> None:
        self.embedding = embedding
        self.store = store
        self.candidates = candidates
        self.rrf_k = rrf_k

    async def retrieve(
        self,
        query: str,
        *,
        version_ids: Sequence[UUID],
        limit: int,
        page_units: PageUnits | None = None,
        graph_lookup: GraphLookup | None = None,
        search_cache: SearchCache | None = None,
    ) -> list[RetrievedChunk]:
        if not version_ids:
            return []
        dense, keywords = await self._text_channels(
            query, version_ids, search_cache=search_cache
        )
        return reciprocal_rank_fusion(dense, keywords, limit=limit, k=self.rrf_k)

    async def _text_channels(
        self,
        query: str,
        version_ids: Sequence[UUID],
        *,
        search_cache: SearchCache | None = None,
    ) -> tuple[list[SearchHit], list[SearchHit]]:
        dense, keywords, _ = await self._text_channels_with_vector(
            query, version_ids, search_cache=search_cache
        )
        return dense, keywords

    async def _text_channels_with_vector(
        self,
        query: str,
        version_ids: Sequence[UUID],
        *,
        search_cache: SearchCache | None = None,
    ) -> tuple[list[SearchHit], list[SearchHit], list[float]]:
        trace = current_retrieval_trace()

        async def run_keywords() -> list[SearchHit]:
            t0 = time.perf_counter()
            res = await asyncio.to_thread(
                self.store.search_keywords,
                query,
                version_ids=version_ids,
                limit=self.candidates,
            )
            if trace is not None:
                trace.keyword_ms += trace.finish("keyword", t0)
            return res

        # 关键词检索不依赖查询向量，与向量化同时进行，缩短首次响应时间
        keyword_task = asyncio.create_task(run_keywords())
        try:
            embed_t0 = time.perf_counter()
            vector: list[float] | None = None
            cache = (
                search_cache
                if search_cache is not None
                else (
                    get_search_cache()
                    if getattr(self.embedding, "cacheable", False)
                    else None
                )
            )
            if cache is not None and cache.enabled:
                vector = await cache.get_embedding(self.embedding.model_id, query)
                if vector is not None and trace is not None:
                    trace.embed_cache_hit = True
            if vector is None:
                vector_started = time.perf_counter()
                vector = await self.embedding.embed_query(query)
                if trace is not None:
                    trace.finish("embed_query", vector_started)
                if cache is not None and cache.enabled:
                    await cache.set_embedding(self.embedding.model_id, query, vector)
            if trace is not None:
                trace.embed_ms += trace.finish("embedding", embed_t0)

            dense_t0 = time.perf_counter()
            dense = await asyncio.to_thread(
                self.store.search_dense,
                vector,
                version_ids=version_ids,
                limit=self.candidates,
            )
            if trace is not None:
                trace.dense_ms += trace.finish("dense", dense_t0)
            keywords = await keyword_task
        finally:
            if not keyword_task.done():
                keyword_task.cancel()
                await asyncio.gather(keyword_task, return_exceptions=True)
        return dense, keywords, vector
