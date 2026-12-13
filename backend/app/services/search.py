"""制度检索：在已发布版本中做混合检索，并补全制度、版本与条文位置，供引用展示。

先在一个短事务中取已发布版本，检索期间不占用数据库连接；补全信息时再次限定已发布，
检索过程中被下架的版本不会出现在结果中。
"""

import logging
import math
import re
import time
from collections.abc import Iterator, Sequence
from datetime import date

import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.cache.search_cache import SearchCache, get_search_cache
from app.core.config import get_rerank_settings
from app.core.exceptions import AppException
from app.db.base import business_today
from app.rag.pipelines import (
    GRAPH_RERANK_PIPELINE,
    PipelineRegistry,
    pipeline_unavailable,
)
from app.rag.retrieval.hybrid import (
    RetrievalTrace,
    bind_retrieval_trace,
    reset_retrieval_trace,
)
from app.rag.retrieval.rerank import RerankerProvider, get_reranker
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository
from app.schemas.search import (
    SearchConfidence,
    SearchConfidenceLevel,
    SearchDocument,
    SearchRequest,
    SearchResponse,
    SearchResult,
    SearchVersion,
)
from app.services.temporal import TemporalPolicy
from app.storage import ObjectStorage
from app.storage.keys import page_image_key

logger = logging.getLogger(__name__)

PAGE_MODALITY = "page"

# 依赖服务的这些错误对用户统一表现为检索暂不可用；具体原因只记日志
_DEPENDENCY_FAILURES = frozenset(
    {
        "EMBEDDING_UNAVAILABLE",
        "EMBEDDING_AUTH_FAILED",
        "VECTOR_STORE_UNAVAILABLE",
        "VISUAL_UNAVAILABLE",
    }
)


def page_image_not_found() -> AppException:
    return AppException(
        code="PAGE_IMAGE_NOT_FOUND", message="页面图片不存在", status_code=404
    )


def search_unavailable() -> AppException:
    return AppException(
        code="SEARCH_UNAVAILABLE",
        message="检索服务暂时不可用，请稍后重试",
        status_code=503,
    )


async def open_page_image(
    chunk_id: int, session: AsyncSession, storage: ObjectStorage
) -> tuple[int, Iterator[bytes]]:
    """读取检索结果的页面图片，只开放已发布版本；返回 (字节数, 内容迭代器)。"""
    async with session.begin():
        rows = await DocumentChunkRepository(session).published_with_context([chunk_id])
    if not rows or rows[0][0].modality != PAGE_MODALITY:
        raise page_image_not_found()
    chunk, version, document = rows[0]
    key = page_image_key(document.id, version.id, chunk.ingest, chunk.page_start)
    try:
        info, chunks = await run_in_threadpool(storage.open_object, key)
    except FileNotFoundError as error:
        raise page_image_not_found() from error
    return info.size, chunks


# 时效性排序加权：默认过滤已废止条文；同分或相近分下优先现行有效，但权重克制以免反超双路第 1 的待核验新规
_VALIDITY_WEIGHT = {
    "effective": 1.03,
    "unknown": 1.0,
    "not_yet_effective": 0.92,
    "amended": 0.9,
    "repealed": 0.75,
}
_MEANINGFUL_QUERY = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

# 传给 Cross-Encoder 精排的单条文最大字符数，控制延迟与 Token 开销
_RERANK_MAX_CHARS = 1500
_RERANK_MAX_CANDIDATES = 30


def _confidence_level(score: int) -> SearchConfidenceLevel:
    if score >= 80:
        return "high"
    if score >= 55:
        return "medium"
    return "low"


def _normalize_rerank_score(value: float) -> float:
    """将精排分数归一化到 [0, 1]：支持 [0, 1] 概率值与原始 logit。"""
    if 0.0 <= value <= 1.0:
        return value
    if value >= 40.0:
        return 1.0
    if value <= -40.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-value))


def compute_hit_confidence(
    result: SearchResult, *, as_of: date | None = None
) -> SearchConfidence:
    """基于多路召回印证、精排相关性与条文时效计算单条检索命中的 0-100 可信度评分。"""
    reasons: list[str] = []
    has_dense = result.dense_rank is not None
    has_keyword = result.keyword_rank is not None
    has_visual = result.visual_rank is not None
    has_graph = result.graph_rank is not None
    low_relevance = False
    effective_bonus = 10

    if result.rerank_score is not None:
        norm = _normalize_rerank_score(result.rerank_score)
        rank_text = f"精排第 {result.rerank_rank} 位" if result.rerank_rank else "已精排复核"
        if norm < 0.25:
            # 跨语言/口语查询在精排模型下原始分偏低（如 0.17~0.25），但语义与词面双路均居前列且相似度较高时给予中置信托底
            is_unanimous_colloquial = (
                norm >= 0.17
                and has_dense
                and has_keyword
                and result.dense_rank == 1
                and result.keyword_rank == 1
                and result.dense_score is not None
                and result.dense_score >= 0.62
            )
            is_cross_lingual_top = (
                norm >= 0.17
                and has_dense
                and has_keyword
                and result.dense_rank == 1
                and (result.keyword_rank or 99) <= 2
                and result.dense_score is not None
                and result.dense_score >= 0.68
            )
            if is_unanimous_colloquial or is_cross_lingual_top:
                low_relevance = True
                score = 56
                reasons.append(
                    f"精排原始分偏低（{rank_text}，可能受跨语言或口语表述影响），但语义与关键词双路均居前列"
                )
            else:
                low_relevance = True
                score = round(25 + norm * 80)
                reasons.append(f"精排相关性偏低（{rank_text}），与检索意图匹配度弱")
        else:
            score = round(35 + norm * 53)
            if norm >= 0.75:
                reasons.append(f"精排相关性高（{rank_text}）")
            elif norm >= 0.45:
                reasons.append(f"精排相关性中等（{rank_text}）")
            else:
                reasons.append(f"精排相关性偏低（{rank_text}），建议核对条文语境")
            if has_dense and has_keyword:
                score += 5
                reasons.append("语义与关键词双路召回印证")
    elif has_dense and has_keyword:
        best_rank = min(result.dense_rank, result.keyword_rank)  # type: ignore[type-var]
        if result.dense_score is not None and 0.0 <= result.dense_score <= 1.0:
            ds = result.dense_score
            if ds >= 0.75:
                score = 78 + (6 if best_rank <= 3 else 3 if best_rank <= 6 else 0)
                reasons.append(
                    f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
                )
            elif ds >= 0.68:
                score = 72 + (4 if best_rank <= 3 else 2 if best_rank <= 6 else 0)
                reasons.append(
                    f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
                )
            elif ds >= 0.63 and result.dense_rank == 1 and result.keyword_rank == 1:
                # 口语/简称精确命中：语义与关键词双双排名第 1 时平滑过渡，避免在 0.68 处断崖掉入 low
                score = round(58 + (ds - 0.63) / 0.05 * 8)
                effective_bonus = 6
                reasons.append(
                    f"语义（第 1）与关键词（第 1）双路首位印证（相似度 {ds:.2f}），建议核对口语简称语境"
                )
            elif ds >= 0.55:
                low_relevance = True
                score = round(38 + (ds - 0.55) / 0.13 * 16)
                reasons.append(
                    f"语义与关键词双路召回但语义相似度偏低（{ds:.2f}），建议谨慎核对条文语境"
                )
            else:
                low_relevance = True
                score = round(20 + ds * 32)
                reasons.append(
                    f"语义相似度很低（{ds:.2f}），可能仅为局部词面巧合命中"
                )
        else:
            score = 74 + (6 if best_rank <= 3 else 3 if best_rank <= 6 else 0)
            reasons.append(
                f"语义（第 {result.dense_rank}）与关键词（第 {result.keyword_rank}）双路召回印证"
            )
    elif has_dense:
        if result.dense_score is not None and 0.0 <= result.dense_score <= 1.0:
            ds = result.dense_score
            if ds >= 0.68:
                score = round(42 + ds * 38)
                if result.dense_rank is not None and result.dense_rank <= 3:
                    score += 4
                reasons.append(f"仅语义通道命中（第 {result.dense_rank} 位），缺少关键词字面印证")
            elif ds >= 0.55:
                low_relevance = True
                score = round(40 + (ds - 0.55) / 0.13 * 14)
                reasons.append(
                    f"仅语义通道弱命中（第 {result.dense_rank} 位，相似度 {ds:.2f}），缺少关键词印证"
                )
            else:
                low_relevance = True
                score = round(18 + ds * 40)
                reasons.append(
                    f"仅语义通道低相关命中（相似度 {ds:.2f}），缺少关键词字面印证"
                )
        else:
            score = 66 + (4 if result.dense_rank is not None and result.dense_rank <= 3 else 0)
            reasons.append(f"仅语义通道命中（第 {result.dense_rank} 位），缺少关键词字面印证")
    elif has_keyword:
        rank = result.keyword_rank or 99
        low_relevance = True
        score = 52 if rank <= 3 else 46 if rank <= 8 else 40
        reasons.append(f"仅关键词字面命中（第 {rank} 位），未进入语义通道前列")
    elif has_visual:
        rank = result.visual_rank or 99
        score = 66 if rank <= 3 else 60
        reasons.append(f"视觉页面通道命中（第 {rank} 位）")
    elif has_graph:
        if result.retrieval_source == "graph_direct_citation":
            score = 64
            reasons.append("由知识图谱直接援引关系补入，建议结合主命中条文核对")
        else:
            score = 52
            reasons.append("由知识图谱关联扩展补入，相关性弱于直接命中条文")
    else:
        score = 55
        reasons.append("已命中已发布制度条文")

    today = as_of if as_of is not None else business_today()
    validity = result.version.validity_status
    is_future_effective = (
        result.version.effective_date is not None
        and result.version.effective_date > today
    )
    if validity == "not_yet_effective" or (
        is_future_effective and validity in ("unknown", "effective")
    ):
        score -= 8
        reasons.append("条文尚未生效（登记生效日晚于当前日期），请注意生效日期")
        score = min(score, 78)
    elif validity == "effective":
        if not low_relevance:
            score += effective_bonus
            reasons.append("条文已核验为现行有效")
        else:
            reasons.append("条文虽为现行有效，但与当前检索词相关性偏低")
    elif validity == "unknown":
        score -= 5
        reasons.append("条文时效状态尚未核验")
    elif validity == "amended":
        score -= 15
        reasons.append("条文已修订，建议核对最新版本")
        score = min(score, 74)
    elif validity == "repealed":
        score -= 25
        reasons.append("条文已废止，请注意时效风险")
        score = min(score, 69)

    clamped = max(0, min(100, score))
    return SearchConfidence(
        score=clamped,
        level=_confidence_level(clamped),
        reasons=reasons,
    )


def compute_search_confidence(results: Sequence[SearchResult]) -> SearchConfidence:
    """基于前列命中条文的相关性、多路印证与时效状态计算本次全文检索整体可信度。"""
    if not results:
        return SearchConfidence(
            score=0,
            level="low",
            reasons=["未在当前可见已发布制度中检索到匹配条文"],
        )

    scored = [
        item.confidence if item.confidence is not None else compute_hit_confidence(item)
        for item in results
    ]
    top_slice = list(results[:3])
    top_scores = [c.score for c in scored[:3]]
    top1 = top_scores[0]
    avg_top = sum(top_scores) / len(top_scores)
    score = round(0.6 * top1 + 0.4 * avg_top)
    first = top_slice[0]
    if (
        top1 >= 55
        and first.rerank_score is not None
        and first.dense_rank == 1
        and (first.keyword_rank or 99) <= 2
        and score < 55
    ):
        score = 55

    reasons: list[str] = []
    if first.rerank_score is not None:
        reasons.append("已通过 Cross-Encoder 精排复核")
    if first.dense_rank is not None and first.keyword_rank is not None:
        reasons.append("首位命中条文获语义与关键词双路印证")
    elif first.dense_rank is not None:
        reasons.append("首位命中条文来自语义通道召回")
    elif first.keyword_rank is not None:
        reasons.append("首位命中条文来自关键词字面匹配")
    elif first.visual_rank is not None:
        reasons.append("首位命中条文来自视觉页面召回")
    elif first.graph_rank is not None:
        reasons.append("首位结果由知识图谱关联补入，建议核对原文")

    high_count = sum(1 for item in scored if item.level == "high")
    if high_count >= 2:
        reasons.append(f"共 {high_count} 条高可信命中条文相互印证")

    statuses = {item.version.validity_status for item in top_slice}
    if statuses == {"effective"}:
        reasons.append(f"前 {len(top_slice)} 条结果均已核验为现行有效")
    elif "repealed" in statuses:
        reasons.append("前列结果包含已废止条文，请注意时效范围")
    elif "amended" in statuses:
        reasons.append("前列结果包含已修订条文，建议核对最新版本")
    else:
        reasons.append("前列结果包含尚未生效或时效待核验条文")

    clamped = max(0, min(100, score))
    return SearchConfidence(
        score=clamped,
        level=_confidence_level(clamped),
        reasons=reasons,
    )


def _attach_confidence(
    response: SearchResponse, *, as_of: date | None = None
) -> SearchResponse:
    """补齐检索结果与整体响应的可信度字段（兼容历史缓存条目）。"""
    needs_update = response.confidence is None or any(
        item.confidence is None for item in response.results
    )
    if not needs_update:
        return response
    enriched = [
        item
        if item.confidence is not None
        else item.model_copy(
            update={"confidence": compute_hit_confidence(item, as_of=as_of)}
        )
        for item in response.results
    ]
    overall = compute_search_confidence(enriched)
    return response.model_copy(update={"results": enriched, "confidence": overall})


async def search(
    payload: SearchRequest,
    session: AsyncSession,
    pipelines: PipelineRegistry,
    *,
    reranker: RerankerProvider | None = None,
    cache: SearchCache | None = None,
    as_of: date | None = None,
) -> SearchResponse:
    started = time.perf_counter()
    pipeline = pipelines.get(payload.pipeline)
    if pipeline.unavailable_reason is not None:
        raise pipeline_unavailable(pipeline.unavailable_reason)
    if not _MEANINGFUL_QUERY.search(payload.query):
        return SearchResponse(
            query=payload.query,
            pipeline=pipeline.name,
            results=[],
            confidence=SearchConfidence(
                score=0,
                level="low",
                reasons=["检索词未包含有效中英文或数字内容"],
            ),
        )
    ingest = pipeline.ingest.name
    rerank_settings = get_rerank_settings()
    want_rerank = (
        payload.rerank
        if payload.rerank is not None
        else (pipeline.name == GRAPH_RERANK_PIPELINE or rerank_settings.rerank_enabled)
    )
    active_reranker = (
        reranker if reranker is not None else (get_reranker() if want_rerank else None)
    )
    use_rerank = bool(
        want_rerank and active_reranker is not None and active_reranker.configured
    )
    fetch_limit = (
        min(
            _RERANK_MAX_CANDIDATES,
            max(
                payload.top_k,
                payload.top_k * rerank_settings.rerank_candidate_multiplier,
            ),
        )
        if use_rerank
        else payload.top_k
    )

    policy = TemporalPolicy.from_search_request(payload, as_of=as_of)
    effective_as_of = policy.effective_as_of

    async with session.begin():
        version_ids = await DocumentVersionRepository(session).published_ids(
            payload.document_ids,
            ingest=ingest,
            include_repealed=policy.include_repealed,
            include_not_yet_effective=policy.include_not_yet_effective,
            validity_status=policy.explicit_validity_status,
            as_of=effective_as_of,
        )

    # 检索结果缓存：仅在有可见版本且非测试假对象（或显式注入 cache）时启用，键绑定 kb_version 与可见版本集
    active_cache = (
        cache
        if cache is not None
        else (
            get_search_cache()
            if getattr(
                getattr(pipeline.retrieval, "embedding", None), "cacheable", False
            )
            else None
        )
    )
    cache_key: str | None = None
    embed_model_id = getattr(
        getattr(pipeline.retrieval, "embedding", None), "model_id", None
    )
    rerank_model = rerank_settings.rerank_model if use_rerank else None
    if active_cache is not None and active_cache.enabled and version_ids:
        kb_version = await active_cache.get_kb_version()
        cache_key = active_cache.search_key(
            kb_version,
            pipeline=pipeline.name,
            query=payload.query,
            version_ids=version_ids,
            top_k=payload.top_k,
            include_repealed=policy.include_repealed,
            include_not_yet_effective=policy.include_not_yet_effective,
            validity_status=policy.explicit_validity_status,
            use_rerank=use_rerank,
            embed_model_id=embed_model_id,
            rerank_model=rerank_model,
            as_of=effective_as_of,
        )
        cached = await active_cache.get_search(cache_key)
        if cached is not None:
            cached = _attach_confidence(cached, as_of=policy.as_of)
            logger.info(
                "search_completed: pipeline=%s cache_hit=true embed_cache=false "
                "versions=%d hits=%d embed_ms=0.0 dense_ms=0.0 keyword_ms=0.0 "
                "graph_expand_ms=0.0 rerank_ms=0.0 total_ms=%.1f",
                pipeline.name,
                len(version_ids),
                len(cached.results),
                (time.perf_counter() - started) * 1000,
            )
            return cached

    async def page_units(pages):
        async with session.begin():
            return await DocumentChunkRepository(session).ids_on_pages(ingest, pages)

    async def graph_lookup(seed_chunk_ids, allowed_version_ids):
        async with session.begin():
            return await GraphRepository(session).expansion_for_chunks(
                seed_chunk_ids, allowed_version_ids
            )

    trace = RetrievalTrace()
    trace_token = bind_retrieval_trace(trace)
    try:
        hits = await pipeline.retrieval.retrieve(
            payload.query,
            version_ids=version_ids,
            limit=fetch_limit,
            page_units=page_units,
            graph_lookup=graph_lookup,
            search_cache=active_cache,
        )
    except AppException as error:
        if error.code not in _DEPENDENCY_FAILURES:
            raise
        logger.warning("search_dependency_failed: %s", error.code)
        raise search_unavailable() from error
    finally:
        reset_retrieval_trace(trace_token)
    retrieved_ms = (time.perf_counter() - started) * 1000

    rerank_ms = 0.0
    results: list[SearchResult] = []
    if hits:
        async with session.begin():
            rows = await DocumentChunkRepository(session).published_with_context(
                [hit.chunk_id for hit in hits]
            )
        found = {
            chunk.id: (chunk, version, document) for chunk, version, document in rows
        }
        candidates = []
        for hit in hits:
            if hit.chunk_id not in found:
                continue
            chunk, version, document = found[hit.chunk_id]
            candidates.append((hit, chunk, version, document))

        rerank_map: dict[int, tuple[int, float]] = {}
        if (
            use_rerank
            and active_reranker is not None
            and len(candidates) > 1
            and all(chunk.modality != PAGE_MODALITY for _, chunk, _, _ in candidates)
        ):
            rerank_started = time.perf_counter()
            passages = [
                f"《{document.title}》{chunk.article or chunk.heading} {chunk.content}".strip()[
                    :_RERANK_MAX_CHARS
                ]
                for _, chunk, _, document in candidates
            ]
            try:
                reranked = await active_reranker.rerank(
                    payload.query, passages, top_n=payload.top_k
                )
                for rank, item in enumerate(reranked, start=1):
                    rerank_map[item.index] = (rank, item.score)
            except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as error:
                logger.warning("search_rerank_failed: %s", type(error).__name__)
            rerank_ms = (time.perf_counter() - rerank_started) * 1000

        preserved_direct: list[tuple[int, object, object, object, object]] = []
        for idx, (hit, chunk, version, document) in enumerate(candidates):
            if rerank_map and idx not in rerank_map:
                if (
                    hit.retrieval_source == "graph_direct_citation"
                    and len(preserved_direct) < 1
                ):
                    preserved_direct.append((idx, hit, chunk, version, document))
                continue
            weight = _VALIDITY_WEIGHT.get(version.validity_status, 1.0)
            r_rank, r_score = rerank_map.get(idx, (None, None))
            base_score = r_score if r_score is not None else hit.score
            results.append(
                SearchResult(
                    chunk_id=chunk.id,
                    score=base_score * weight,
                    dense_rank=hit.dense_rank,
                    dense_score=hit.dense_score,
                    keyword_rank=hit.keyword_rank,
                    keyword_score=hit.keyword_score,
                    visual_rank=hit.visual_rank,
                    visual_score=hit.visual_score,
                    graph_rank=hit.graph_rank,
                    graph_score=hit.graph_score,
                    rerank_rank=r_rank,
                    rerank_score=r_score,
                    retrieval_source=hit.retrieval_source,
                    relation_type=hit.relation_type,
                    seed_chunk_id=hit.seed_chunk_id,
                    document=SearchDocument(
                        id=document.id,
                        title=document.title,
                        issuer=document.issuer,
                    ),
                    version=SearchVersion(
                        id=version.id,
                        document_number=version.document_number,
                        version_note=version.version_note,
                        published_date=version.published_date,
                        effective_date=version.effective_date,
                        expiry_date=version.expiry_date,
                        validity_status=version.validity_status,
                        source_url=version.source_url,
                    ),
                    ordinal=chunk.ordinal,
                    chapter=chunk.chapter,
                    section=chunk.section,
                    article=chunk.article,
                    heading=chunk.heading,
                    content=chunk.content,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    bbox=chunk.bbox,
                    modality=chunk.modality,
                    has_image=chunk.modality == PAGE_MODALITY,
                )
            )
        if not rerank_map and results:
            # 防止纯图谱扩展条文（无主路召回）因上位法 effective 时效加权反超直接命中的 unknown 新规
            direct_scores = [
                item.score
                for item in results
                if item.dense_rank is not None
                or item.keyword_rank is not None
                or item.visual_rank is not None
            ]
            if direct_scores:
                graph_cap = min(direct_scores) * 0.99
                graph_only = [
                    item
                    for item in results
                    if item.dense_rank is None
                    and item.keyword_rank is None
                    and item.visual_rank is None
                    and item.graph_rank is not None
                ]
                if graph_only:
                    max_graph_score = max(item.score for item in graph_only)
                    if max_graph_score > graph_cap and max_graph_score > 0:
                        scale = graph_cap / max_graph_score
                        results = [
                            item.model_copy(update={"score": item.score * scale})
                            if (
                                item.dense_rank is None
                                and item.keyword_rank is None
                                and item.visual_rank is None
                                and item.graph_rank is not None
                            )
                            else item
                            for item in results
                        ]
        results.sort(key=lambda item: (-item.score, item.chunk_id))
        if rerank_map and preserved_direct and payload.top_k >= 2:
            # 精排按字面重排时，为 1 条已验证的直接援引条文保留末位保底槽位
            _, hit, chunk, version, document = preserved_direct[0]
            results = results[: payload.top_k - 1]
            floor_score = results[-1].score * 0.99 if results else hit.score
            results.append(
                SearchResult(
                    chunk_id=chunk.id,
                    score=floor_score,
                    dense_rank=hit.dense_rank,
                    dense_score=hit.dense_score,
                    keyword_rank=hit.keyword_rank,
                    keyword_score=hit.keyword_score,
                    visual_rank=hit.visual_rank,
                    visual_score=hit.visual_score,
                    graph_rank=hit.graph_rank,
                    graph_score=hit.graph_score,
                    rerank_rank=None,
                    rerank_score=None,
                    retrieval_source=hit.retrieval_source,
                    relation_type=hit.relation_type,
                    seed_chunk_id=hit.seed_chunk_id,
                    document=SearchDocument(
                        id=document.id,
                        title=document.title,
                        issuer=document.issuer,
                    ),
                    version=SearchVersion(
                        id=version.id,
                        document_number=version.document_number,
                        version_note=version.version_note,
                        published_date=version.published_date,
                        effective_date=version.effective_date,
                        expiry_date=version.expiry_date,
                        validity_status=version.validity_status,
                        source_url=version.source_url,
                    ),
                    ordinal=chunk.ordinal,
                    chapter=chunk.chapter,
                    section=chunk.section,
                    article=chunk.article,
                    heading=chunk.heading,
                    content=chunk.content,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    bbox=chunk.bbox,
                    modality=chunk.modality,
                    has_image=chunk.modality == PAGE_MODALITY,
                )
            )
        else:
            results = results[: payload.top_k]
    response = _attach_confidence(
        SearchResponse(
            query=payload.query, pipeline=pipeline.name, results=results
        ),
        as_of=policy.as_of,
    )
    if active_cache is not None and cache_key is not None:
        await active_cache.set_search(cache_key, response)

    # 只记录耗时与数量，不记录用户的问题
    logger.info(
        "search_completed: pipeline=%s cache_hit=false embed_cache=%s versions=%d hits=%d "
        "embed_ms=%.1f dense_ms=%.1f keyword_ms=%.1f graph_expand_ms=%.1f "
        "rerank_ms=%.1f retrieval_ms=%.1f total_ms=%.1f",
        pipeline.name,
        str(trace.embed_cache_hit).lower(),
        len(version_ids),
        len(results),
        trace.embed_ms,
        trace.dense_ms,
        trace.keyword_ms,
        trace.graph_lookup_ms + trace.graph_expand_ms,
        rerank_ms,
        retrieved_ms,
        (time.perf_counter() - started) * 1000,
    )
    return response
