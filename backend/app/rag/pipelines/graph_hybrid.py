"""图谱增强混合检索（graph-hybrid）：在条文结构化混合检索基础上沿制度关系图谱做 1 跳扩展。

三阶段流程：
1. 一阶段：调用与 structured-hybrid 相同的稠密向量 + BM25 两路召回，取 Top-K 种子切片并保留查询向量；
2. 二阶段：通过 graph_lookup 查 MySQL 制度关系与条文提及（仅已发布来源、非驳回、非 semantic 语义推断），
   获取种子切片直接引用的对方条文，以及沿 repeals / amends / based_on / cites 的 1 跳关联制度版本；
3. 三阶段：优先直接补入明确被引用的对方条文；若未达到补充上限，则在 1 跳关联制度范围内复用一阶段查询向量
   做受限补充召回（每次最多补充 2～3 条以控制噪声），与主结果加权融合去重。
"""

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from app.cache.search_cache import SearchCache

from app.rag.indexing import EmbeddingProvider, SearchHit, VectorStore
from app.rag.models import GraphExpansion, GraphLookup, PageUnits
from app.rag.retrieval.hybrid import (
    CANDIDATES_PER_PATH,
    RRF_K,
    HybridRetriever,
    RetrievedChunk,
    current_retrieval_trace,
    reciprocal_rank_fusion,
)

logger = logging.getLogger(__name__)

# 默认只用前 6 条高相关种子触发图谱扩展，避免尾部低相关命中引入噪声
DEFAULT_SEED_TOP_K = 6
# 每次最多新补入 3 条图谱扩展切片（当 limit 较小时按 limit // 2 进一步收紧）
DEFAULT_MAX_EXTRA = 3
# 1 跳关联制度内受限补充检索的每路候选数
DEFAULT_SUPPLEMENTARY_CANDIDATES = 12
# 直接条文引用得分相对触发种子分数的系数
DIRECT_CITATION_FACTOR = 0.85
# 受限补充召回得分的缩放系数
SUPPLEMENTARY_SCORE_FACTOR = 0.75
# 已被一阶段命中的切片同时被图谱印证时的 RRF 加分权重
GRAPH_CONFIRM_WEIGHT = 0.35


class GraphHybridRetriever(HybridRetriever):
    """知识图谱增强混合检索：复用条文结构化索引（dense + keyword），无需重建向量库。"""

    requires = frozenset({"dense", "keyword"})

    def __init__(
        self,
        embedding: EmbeddingProvider,
        store: VectorStore,
        *,
        candidates: int = CANDIDATES_PER_PATH,
        rrf_k: int = RRF_K,
        seed_top_k: int = DEFAULT_SEED_TOP_K,
        max_extra: int = DEFAULT_MAX_EXTRA,
        supplementary_candidates: int = DEFAULT_SUPPLEMENTARY_CANDIDATES,
    ) -> None:
        super().__init__(embedding, store, candidates=candidates, rrf_k=rrf_k)
        self.seed_top_k = seed_top_k
        self.max_extra = max_extra
        self.supplementary_candidates = supplementary_candidates

    async def retrieve(
        self,
        query: str,
        *,
        version_ids: Sequence[UUID],
        limit: int,
        page_units: PageUnits | None = None,
        graph_lookup: GraphLookup | None = None,
        search_cache: "SearchCache | None" = None,
    ) -> list[RetrievedChunk]:
        if not version_ids or limit <= 0:
            return []

        started = time.perf_counter()
        dense, keywords, query_vector = await self._text_channels_with_vector(
            query, version_ids, search_cache=search_cache
        )
        primary = reciprocal_rank_fusion(dense, keywords, limit=limit, k=self.rrf_k)
        stage1_ms = (time.perf_counter() - started) * 1000

        if not primary or graph_lookup is None:
            logger.info(
                "graph_hybrid_retrieve: seeds=%d direct_cites=0 related_versions=0 "
                "expanded=0 stage1_ms=%.0f graph_lookup_ms=0 graph_expand_ms=0 total_ms=%.0f",
                len(primary),
                stage1_ms,
                stage1_ms,
            )
            return primary

        lookup_started = time.perf_counter()
        seeds = primary[: min(len(primary), self.seed_top_k)]
        seed_ids = [hit.chunk_id for hit in seeds]
        expansion = await graph_lookup(seed_ids, version_ids)
        graph_lookup_ms = (time.perf_counter() - lookup_started) * 1000
        trace = current_retrieval_trace()
        if trace is not None:
            trace.graph_lookup_ms += graph_lookup_ms

        if not expansion.direct_citations and not expansion.related_version_ids:
            total_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "graph_hybrid_retrieve: seeds=%d direct_cites=0 related_versions=0 "
                "expanded=0 stage1_ms=%.0f graph_lookup_ms=%.0f graph_expand_ms=0 total_ms=%.0f",
                len(seeds),
                stage1_ms,
                graph_lookup_ms,
                total_ms,
            )
            return primary

        expand_started = time.perf_counter()
        merged, expanded_count = await self._expand_and_merge(
            query=query,
            query_vector=query_vector,
            primary=primary,
            expansion=expansion,
            limit=limit,
        )
        graph_expand_ms = (time.perf_counter() - expand_started) * 1000
        if trace is not None:
            trace.graph_expand_ms += graph_expand_ms
        total_ms = (time.perf_counter() - started) * 1000

        logger.info(
            "graph_hybrid_retrieve: seeds=%d direct_cites=%d related_versions=%d "
            "expanded=%d stage1_ms=%.0f graph_lookup_ms=%.0f graph_expand_ms=%.0f total_ms=%.0f",
            len(seeds),
            len(expansion.direct_citations),
            len(expansion.related_version_ids),
            expanded_count,
            stage1_ms,
            graph_lookup_ms,
            graph_expand_ms,
            total_ms,
        )
        return merged

    async def _expand_and_merge(
        self,
        *,
        query: str,
        query_vector: list[float],
        primary: list[RetrievedChunk],
        expansion: GraphExpansion,
        limit: int,
    ) -> tuple[list[RetrievedChunk], int]:
        max_extra = min(self.max_extra, max(1, limit // 2))
        primary_by_id = {hit.chunk_id: hit for hit in primary}

        # 收集图谱候选：(chunk_id, target_score, raw_graph_score, is_direct)
        direct_candidates: dict[int, tuple[float, float]] = {}
        for cite in expansion.direct_citations:
            seed = primary_by_id.get(cite.seed_chunk_id)
            if seed is None:
                continue
            target_score = seed.score * DIRECT_CITATION_FACTOR
            prev = direct_candidates.get(cite.target_chunk_id)
            if prev is None or target_score > prev[0]:
                direct_candidates[cite.target_chunk_id] = (target_score, 1.0)

        ordered_candidates: list[tuple[int, float, float, bool]] = [
            (chunk_id, score, raw, True)
            for chunk_id, (score, raw) in sorted(
                direct_candidates.items(), key=lambda item: (-item[1][0], item[0])
            )
        ]

        new_direct_count = sum(
            1 for chunk_id, *_ in ordered_candidates if chunk_id not in primary_by_id
        )

        # 若直接引用不足补充上限，则在 1 跳关联制度内复用一阶段查询向量做受限补充检索
        if new_direct_count < max_extra and expansion.related_version_ids:
            supp_hits = await self._supplementary_retrieve(
                query, query_vector, expansion.related_version_ids
            )
            seen_candidates = {chunk_id for chunk_id, *_ in ordered_candidates}
            keep_primary = max(1, limit - max_extra)
            anchor_score = primary[min(keep_primary - 1, len(primary) - 1)].score
            for supp in supp_hits:
                if supp.chunk_id in seen_candidates:
                    continue
                seen_candidates.add(supp.chunk_id)
                discounted = supp.score * SUPPLEMENTARY_SCORE_FACTOR
                if len(primary) >= limit:
                    discounted = min(discounted, anchor_score * 0.96)
                ordered_candidates.append(
                    (supp.chunk_id, discounted, supp.score, False)
                )

        # 区分“图谱印证已有主结果”与“新补入的图谱结果”
        confirmed_boosts: dict[int, tuple[int, float]] = {}
        new_additions: list[RetrievedChunk] = []
        graph_rank = 0
        for chunk_id, target_score, raw_score, _is_direct in ordered_candidates:
            if chunk_id in primary_by_id:
                graph_rank += 1
                confirmed_boosts[chunk_id] = (graph_rank, raw_score)
                continue
            if len(new_additions) >= max_extra:
                continue
            graph_rank += 1
            new_additions.append(
                RetrievedChunk(
                    chunk_id=chunk_id,
                    score=target_score,
                    graph_rank=graph_rank,
                    graph_score=raw_score,
                )
            )

        # 保留足够数量的主结果，避免图谱扩展挤掉核心主命中
        keep_count = max(0, limit - len(new_additions))
        merged: list[RetrievedChunk] = []
        for hit in primary[:keep_count]:
            boost = confirmed_boosts.get(hit.chunk_id)
            if boost is None:
                merged.append(hit)
            else:
                g_rank, g_score = boost
                merged.append(
                    replace(
                        hit,
                        score=hit.score + GRAPH_CONFIRM_WEIGHT / (self.rrf_k + g_rank),
                        graph_rank=g_rank,
                        graph_score=g_score,
                    )
                )
        merged.extend(new_additions)
        merged.sort(key=lambda item: (-item.score, item.chunk_id))
        return merged[:limit], len(new_additions)

    async def _supplementary_retrieve(
        self,
        query: str,
        query_vector: list[float],
        related_version_ids: Sequence[UUID],
    ) -> list[RetrievedChunk]:
        """在 1 跳关联制度版本范围内做受限混合检索，复用一阶段查询向量。"""
        keyword_task = asyncio.create_task(
            asyncio.to_thread(
                self.store.search_keywords,
                query,
                version_ids=related_version_ids,
                limit=self.supplementary_candidates,
            )
        )
        try:
            dense: list[SearchHit] = await asyncio.to_thread(
                self.store.search_dense,
                query_vector,
                version_ids=related_version_ids,
                limit=self.supplementary_candidates,
            )
            keywords: list[SearchHit] = await keyword_task
        finally:
            if not keyword_task.done():
                keyword_task.cancel()
                await asyncio.gather(keyword_task, return_exceptions=True)
        return reciprocal_rank_fusion(
            dense, keywords, limit=self.supplementary_candidates, k=self.rrf_k
        )
