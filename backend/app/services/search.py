"""制度检索：在已发布版本中做混合检索，并补全制度、版本与条文位置，供引用展示。

先在一个短事务中取已发布版本，检索期间不占用数据库连接；补全信息时再次限定已发布，
检索过程中被下架的版本不会出现在结果中。
"""

import logging
import re
import time
from collections.abc import Iterator
from datetime import date

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.agent.articles import _article_search_variants, article_label
from app.agent.turn_trace import record_search
from app.cache.search_cache import SearchCache, get_search_cache
from app.core.config import get_rerank_settings
from app.core.exceptions import AppException
from app.models.document import Document, DocumentChunk
from app.rag import DEFAULT_INGEST
from app.rag.pipelines import (
    GRAPH_HYBRID_PIPELINE,
    GRAPH_RERANK_PIPELINE,
    PipelineRegistry,
    pipeline_unavailable,
)
from app.rag.retrieval.coverage import broad_query, expand_section
from app.rag.retrieval.hybrid import (
    RetrievalTrace,
    RetrievedChunk,
    bind_retrieval_trace,
    reset_retrieval_trace,
)
from app.rag.retrieval.rerank import RerankerProvider, get_reranker
from app.rag.retrieval.terminology import expand_financial_query, fuse_query_hits
from app.repositories.documents import (
    DocumentChunkRepository,
    DocumentVersionRepository,
)
from app.repositories.graph import GraphRepository
from app.schemas.search import (
    SearchCoverage,
    SearchDocument,
    SearchRequest,
    SearchResponse,
    SearchResult,
    SearchVersion,
)
from app.services.search_match import attach_confidence as _attach_confidence
from app.services.search_match import compute_hit_confidence as compute_hit_confidence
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
    policy = TemporalPolicy.from_search_request(payload, as_of=as_of)
    explicit_date = payload.as_of is not None or as_of is not None
    if not _MEANINGFUL_QUERY.search(payload.query):
        return SearchResponse(
            query=payload.query,
            pipeline=pipeline.name,
            results=[],
            coverage=SearchCoverage(
                as_of=policy.as_of,
                document_count=0,
                version_count=0,
                unique_hit_count=0,
                gaps=["检索词未包含有效中英文或数字内容"],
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

    effective_as_of = policy.effective_as_of

    trace = RetrievalTrace(started=started)
    scope_started = time.perf_counter()
    async with session.begin():
        version_ids = await DocumentVersionRepository(session).published_ids(
            payload.document_ids,
            ingest=ingest,
            include_repealed=policy.include_repealed,
            include_not_yet_effective=policy.include_not_yet_effective,
            validity_status=policy.explicit_validity_status,
            as_of=effective_as_of,
        )
    trace.finish("mysql_scope", scope_started)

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
    expand = (
        pipeline.name == GRAPH_HYBRID_PIPELINE
        and ingest == DEFAULT_INGEST
        and not use_rerank
        and payload.top_k >= 5
        and broad_query(payload.query)
    )
    expanded_query = (
        None if ingest != DEFAULT_INGEST else expand_financial_query(payload.query)
    )
    cache_key: str | None = None
    embed_model_id = getattr(
        getattr(pipeline.retrieval, "embedding", None), "model_id", None
    )
    rerank_model = getattr(active_reranker, "model_id", None) if use_rerank else None
    domain = (
        getattr(active_reranker, "score_domain", "unknown") if use_rerank else "unknown"
    )
    if active_cache is not None and active_cache.enabled and version_ids:
        cache_started = time.perf_counter()
        kb_version = await active_cache.get_kb_version()
        cache_pipeline = pipeline.name
        if expand:
            cache_pipeline += ":section-v1"
        if expanded_query:
            cache_pipeline += ":term-v1"
        cache_key = active_cache.search_key(
            kb_version,
            pipeline=cache_pipeline,
            query=payload.query,
            version_ids=version_ids,
            top_k=payload.top_k,
            include_repealed=policy.include_repealed,
            include_not_yet_effective=policy.include_not_yet_effective,
            validity_status=policy.explicit_validity_status,
            use_rerank=use_rerank,
            embed_model_id=embed_model_id,
            rerank_model=rerank_model,
            rerank_score_domain=domain,
            temporal_mode=policy.mode,
            as_of=policy.as_of,
        )
        cached = await active_cache.get_search(cache_key)
        trace.finish("cache_read", cache_started)
        if cached is not None:
            cached = _attach_confidence(
                cached.model_copy(update={"query": payload.query}),
                as_of=policy.as_of,
                temporal_mode=policy.mode,
                explicit_date=explicit_date,
            )
            logger.info(
                "search_completed: pipeline=%s cache_hit=true embed_cache=false "
                "versions=%d hits=%d embed_ms=0.0 dense_ms=0.0 keyword_ms=0.0 "
                "graph_expand_ms=0.0 rerank_ms=0.0 total_ms=%.1f",
                pipeline.name,
                len(version_ids),
                len(cached.results),
                (time.perf_counter() - started) * 1000,
            )
            record_search(
                payload,
                cached,
                version_ids,
                (time.perf_counter() - started) * 1000,
                cache_hit=True,
                timing=trace.spans,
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

    direct = []
    locator = re.fullmatch(
        r"(?:《([^《》]+)》|([^《》]+?))\s*(第[0-9０-９零〇一二两三四五六七八九十百千]+条(?:之[0-9一二三四五六七八九十]+)?)",
        payload.query.strip(),
    )
    if (
        locator
        and version_ids
        and ingest == DEFAULT_INGEST
        and (label := article_label(locator[3]))
    ):
        direct_started = time.perf_counter()
        raw_title = (locator[1] or locator[2]).strip()
        title_candidates = list(
            dict.fromkeys(
                [raw_title]
                + (
                    [f"中华人民共和国{raw_title}"]
                    if not raw_title.startswith("中华人民共和国")
                    else []
                )
            )
        )
        variants = _article_search_variants(label)
        async with session.begin():
            base_stmt = (
                select(
                    DocumentChunk.id,
                    DocumentChunk.article,
                    DocumentChunk.version_id,
                    DocumentChunk.ordinal,
                )
                .join(Document, Document.id == DocumentChunk.document_id)
                .where(
                    Document.title.in_(title_candidates),
                    DocumentChunk.version_id.in_(version_ids),
                    DocumentChunk.ingest == ingest,
                )
                .order_by(DocumentChunk.ordinal)
            )
            rows = (
                await session.execute(
                    base_stmt.where(DocumentChunk.article.in_(variants))
                )
            ).all()
            if not rows:
                rows = (await session.execute(base_stmt)).all()
        trace.finish("mysql_direct", direct_started)
        matches = [r for r in rows if article_label(r.article or "") == label]
        if len({r.version_id for r in matches}) == 1:
            direct = [
                RetrievedChunk(chunk_id=r.id, score=1 / (60 + rank), keyword_rank=rank)
                for rank, r in enumerate(matches[: payload.top_k], 1)
            ]
            use_rerank = False
            expand = False
    retrieval_started = time.perf_counter()
    trace_token = bind_retrieval_trace(trace)
    if direct:
        expanded_query = None
    try:
        hits = direct or await pipeline.retrieval.retrieve(
            payload.query,
            version_ids=version_ids,
            limit=fetch_limit,
            page_units=page_units,
            graph_lookup=graph_lookup,
            search_cache=active_cache,
        )
        if expanded_query and not direct:
            syn_started = time.perf_counter()
            syn_hits = await pipeline.retrieval.retrieve(
                expanded_query,
                version_ids=version_ids,
                limit=fetch_limit,
                page_units=page_units,
                graph_lookup=None,
                search_cache=active_cache,
            )
            trace.finish("terminology_expand", syn_started)
            # Only blend synonym-expanded hits into a larger candidate pool so
            # exact/top hits from the original query stay anchored near the top.
            hits = fuse_query_hits(hits, syn_hits, limit=fetch_limit)
    except AppException as error:
        if error.code not in _DEPENDENCY_FAILURES:
            raise
        logger.warning("search_dependency_failed: %s", error.code)
        raise search_unavailable() from error
    finally:
        reset_retrieval_trace(trace_token)
    retrieved_ms = trace.finish("retrieval", retrieval_started)

    rerank_ms = 0.0
    results: list[SearchResult] = []
    if hits:
        hydrate_started = time.perf_counter()
        async with session.begin():
            repo = DocumentChunkRepository(session)
            rows = await repo.published_with_context([hit.chunk_id for hit in hits])
            if expand:
                hits, rows = await expand_section(
                    repo, hits, rows, version_ids, payload.query
                )
        trace.finish("mysql_hydrate", hydrate_started)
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
                    expanded_query or payload.query, passages, top_n=payload.top_k
                )
                for rank, item in enumerate(reranked, start=1):
                    rerank_map[item.index] = (rank, item.score)
            except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as error:
                logger.warning("search_rerank_failed: %s", type(error).__name__)
            rerank_ms = trace.finish("rerank", rerank_started)

        def _build_result(
            hit,
            chunk,
            version,
            document,
            *,
            score: float,
            rerank_rank: int | None = None,
            rerank_score: float | None = None,
            rerank_score_domain: str = "unknown",
        ) -> SearchResult:
            return SearchResult(
                chunk_id=chunk.id,
                score=score,
                dense_rank=hit.dense_rank,
                dense_score=hit.dense_score,
                keyword_rank=hit.keyword_rank,
                keyword_score=hit.keyword_score,
                visual_rank=hit.visual_rank,
                visual_score=hit.visual_score,
                graph_rank=hit.graph_rank,
                graph_score=hit.graph_score,
                rerank_rank=rerank_rank,
                rerank_score=rerank_score,
                rerank_score_domain=rerank_score_domain,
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
                _build_result(
                    hit,
                    chunk,
                    version,
                    document,
                    score=base_score * weight,
                    rerank_rank=r_rank,
                    rerank_score=r_score,
                    rerank_score_domain=domain if r_score is not None else "unknown",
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
                _build_result(hit, chunk, version, document, score=floor_score)
            )
        else:
            results = results[: payload.top_k]
    response = _attach_confidence(
        SearchResponse(query=payload.query, pipeline=pipeline.name, results=results),
        as_of=policy.as_of,
        temporal_mode=policy.mode,
        explicit_date=explicit_date,
    )
    if active_cache is not None and cache_key is not None:
        cache_started = time.perf_counter()
        await active_cache.set_search(cache_key, response)
        trace.finish("cache_write", cache_started)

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
    record_search(
        payload,
        response,
        version_ids,
        (time.perf_counter() - started) * 1000,
        cache_hit=False,
        timing=trace.spans,
        embed_cache_hit=trace.embed_cache_hit if "embedding" in trace.spans else None,
    )
    return response
