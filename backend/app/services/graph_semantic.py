"""制度之间的语义相近关系：条文里没写、但内容相近的制度，用向量近邻推断。

每部已发布制度取一组有代表性的切片向量，求质心；用质心在其他已发布制度的切片里做稠密检索，
把命中按制度汇总，取每部制度最靠前几个切片的平均相似度作为制度相似度。只有**互为近邻**
（你在我的前几名里，我也在你的前几名里）且相似度达到阈值的一对才连边，这样不会让“万能”的
通用制度成为几十部制度的邻居。

推断不是条文写下的事实，所以：

- 关系类型是 ``related``，方法是 ``semantic``，图里画成无箭头的点线，置信度就是相似度；
- 名称完全相同的一对是同一份文件被导入了多次，属于重复而不是相近，不连边（管理员在复核页能看到这些重复）；
- 条文里已经写明关系（任何一个方向）的一对不再重复推断；
- 管理员确认或驳回过的语义关系在重建时保留。
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from math import sqrt
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graph import canonical_key
from app.models.graph import DocumentRelation
from app.rag.indexing import VectorStore
from app.repositories.graph import GraphRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SemanticOptions:
    # 每部制度最多保留几个近邻
    neighbors: int = 5
    # 制度相似度（余弦）达到它才算相近。130 部真实制度上校准：0.80 只连出 7 对，
    # 0.75 连出 33 对，抽查九成是同主题的制度（各类监管评级办法、同一政策的联合通知等）
    min_similarity: float = 0.75
    # 取质心时每部制度至多采样几个切片
    sample_chunks: int = 120
    # 每部制度的质心检索时取回多少个切片命中
    hits_per_document: int = 80
    # 制度相似度取最靠前的几个命中的平均；命中少于它的一半时视为偶然
    top_hits: int = 3


@dataclass(slots=True)
class SemanticResult:
    documents: int = 0
    # 互为近邻、达到阈值的制度对
    pairs: int = 0
    # 其中条文里已经写明关系、不再推断的
    already_related: int = 0
    # 其中名称完全相同的：同一份文件被导入了多次，是重复而不是相近，不连边
    duplicates: int = 0
    written: int = 0


def _centroid(vectors: list[list[float]]) -> list[float] | None:
    if not vectors:
        return None
    total = [sum(column) for column in zip(*vectors, strict=True)]
    norm = sqrt(sum(value * value for value in total))
    return [value / norm for value in total] if norm else None


def _sample(items: list[int], limit: int) -> list[int]:
    """均匀抽样，保留开头与结尾，使质心覆盖整部制度而不只是总则。"""
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(index * step)] for index in range(limit)]


async def build_semantic_relations(
    sessions: async_sessionmaker[AsyncSession],
    store: VectorStore,
    options: SemanticOptions | None = None,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> SemanticResult:
    options = options or SemanticOptions()
    async with sessions() as session, session.begin():
        graph = GraphRepository(session)
        layout = await graph.published_chunk_layout()
        stated = await graph.stated_pairs()
        titles = await graph.document_titles(
            {document_id for _, document_id, _ in layout}
        )

    chunks_of: dict[UUID, list[int]] = {}
    version_of: dict[UUID, UUID] = {}
    document_of: dict[int, UUID] = {}
    for chunk_id, document_id, version_id in layout:
        chunks_of.setdefault(document_id, []).append(chunk_id)
        version_of[document_id] = version_id
        document_of[chunk_id] = document_id

    result = SemanticResult(documents=len(version_of))
    nearest: dict[UUID, dict[UUID, float]] = {}
    for number, document_id in enumerate(version_of, start=1):
        if on_progress:
            on_progress(number, len(version_of))
        sampled = _sample(chunks_of[document_id], options.sample_chunks)
        vectors = await asyncio.to_thread(store.fetch_vectors, sampled)
        centroid = _centroid(list(vectors.values()))
        if centroid is None:
            continue
        hits = await asyncio.to_thread(
            store.search_dense,
            centroid,
            version_ids=[v for d, v in version_of.items() if d != document_id],
            limit=options.hits_per_document,
        )
        scores: dict[UUID, list[float]] = {}
        for hit in hits:
            other = document_of.get(hit.chunk_id)
            if other is not None and other != document_id:
                scores.setdefault(other, []).append(hit.score)
        enough = max(2, options.top_hits // 2 + 1)
        similarity = {
            other: sum(top) / len(top)
            for other, found in scores.items()
            if len(found) >= enough
            for top in [sorted(found, reverse=True)[: options.top_hits]]
        }
        ranked = sorted(similarity.items(), key=lambda item: (-item[1], str(item[0])))
        nearest[document_id] = {
            other: value
            for other, value in ranked[: options.neighbors]
            if value >= options.min_similarity
        }

    # 互为近邻才连边；一对只写一行，来源取 ID 较小的一方，关系无方向
    by_source: dict[UUID, list[tuple[UUID, float]]] = {}
    for first, neighbours in nearest.items():
        for second, value in neighbours.items():
            if str(first) >= str(second) or first not in nearest.get(second, {}):
                continue
            result.pairs += 1
            if canonical_key(titles[first]) == canonical_key(titles[second]):
                result.duplicates += 1
                continue
            if frozenset((first, second)) in stated:
                result.already_related += 1
                continue
            mutual = (value + nearest[second][first]) / 2
            by_source.setdefault(first, []).append((second, mutual))

    for document_id, version_id in version_of.items():
        relations = [
            DocumentRelation(
                source_version_id=version_id,
                source_document_id=document_id,
                target_document_id=other,
                target_title=titles[other][:512],
                target_key=canonical_key(titles[other])[:255],
                relation_type="related",
                method="semantic",
                confidence=max(1, min(99, round(value * 100))),
                mentions=1,
                excerpt=f"内容语义相近，相似度 {value:.2f}",
            )
            # 相似度高的排在前面：规范化后同名的两部制度，留下更相近的那一部
            for other, value in sorted(
                by_source.get(document_id, []),
                key=lambda item: (-item[1], str(item[0])),
            )
            if canonical_key(titles[other])
        ]
        async with sessions() as session, session.begin():
            result.written += await GraphRepository(session).replace_semantic_relations(
                version_id, relations
            )
    return result
