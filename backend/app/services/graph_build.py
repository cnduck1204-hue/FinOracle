"""版本关系的构建：从条文抽取关系、解析目标并写入，同时回填指向本制度的未解析关系。

解析任务保存切片后调用 build_version_relations；制度入库顺序无关紧要：先入库的制度引用了后入库的，
后者解析完成时会把前者遗留的“未收录”关系回填成指向它的关系。
"""

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graph import ChunkText, TitleIndex, canonical_key, extract_number
from app.graph.extract import extract_relations
from app.models.document import Document, DocumentVersion
from app.models.graph import DocumentRelation, RelationMention
from app.repositories.documents import DocumentChunkRepository
from app.repositories.graph import GraphRepository
from app.services.document_errors import version_not_found

logger = logging.getLogger(__name__)

# 目标是靠“标题差一个字”的容错解析到的，置信度相应降低
FUZZY_PENALTY = 15


def _normalized_numbers(raw_numbers: list[str]) -> list[str]:
    return [number for raw in raw_numbers if (number := extract_number(raw))]


async def _resolve_pending(
    graph: GraphRepository,
    document: Document,
    numbers: list[str],
    index: TitleIndex,
) -> int:
    """把此前未解析、现在能解析到库内制度的关系回填。返回回填条数。"""
    filled = 0
    for relation in await graph.pending({canonical_key(document.title)}, numbers):
        target = index.resolve(relation.target_title, relation.target_number)
        if target is not None and target != relation.source_document_id:
            relation.target_document_id = target
            filled += 1
    return filled


async def build_version_relations(
    session: AsyncSession, version_id: UUID, *, index: TitleIndex | None = None
) -> int:
    """重建版本的关系，返回写入条数。须在调用方的事务内执行。

    index 为空时从数据库构建；批量重建时传入同一个索引可避免重复读取全部制度。
    """
    # 不刷新已加载的对象：解析任务在同一事务里还有尚未提交的版本状态变更
    version = await session.get(DocumentVersion, version_id)
    if version is None:
        raise version_not_found()
    document = await session.get(Document, version.document_id)
    chunks = await DocumentChunkRepository(session).all_for_version(version_id)
    graph = GraphRepository(session)
    if index is None:
        index = TitleIndex(await graph.title_index_entries())

    numbers = _normalized_numbers(await graph.version_numbers(document.id))
    extracted = extract_relations(
        [ChunkText(chunk.id, chunk.content) for chunk in chunks],
        own_title=document.title,
        own_numbers=numbers,
    )
    relations: list[tuple[DocumentRelation, list[RelationMention]]] = []
    for item in extracted:
        target = index.resolve(item.target_title, item.target_number)
        confidence = item.confidence
        if target is None and (target := index.resolve_fuzzy(item.target_title)):
            # 标题只差一个字，多半是 OCR 识别错误；能连上，但置信度低于精确匹配
            confidence = max(40, confidence - FUZZY_PENALTY)
        if target == document.id:
            continue
        # 解析不到、名称也不像制度的引用（书名、表格名等）不进入图
        if target is None and not item.regulation_like:
            continue
        relation = DocumentRelation(
            source_version_id=version.id,
            source_document_id=document.id,
            target_document_id=target,
            target_title=item.target_title[:512],
            target_key=item.target_key[:255],
            target_number=item.target_number,
            relation_type=item.relation_type,
            method="rule",
            confidence=confidence,
            mentions=min(item.mentions, 32000),
            article=item.article,
            evidence_chunk_id=item.chunk_id,
            excerpt=item.excerpt[:600],
        )
        mentions = [
            RelationMention(
                ordinal=ordinal,
                chunk_id=occurrence.chunk_id,
                relation_type=occurrence.relation_type,
                cited_article=occurrence.article,
                excerpt=occurrence.excerpt[:600],
            )
            for ordinal, occurrence in enumerate(item.occurrences)
        ]
        relations.append((relation, mentions))
    await graph.replace_rule_relations(version.id, relations)
    await _resolve_pending(graph, document, numbers, index)
    return len(relations)


async def build_version_relations_quietly(
    session: AsyncSession, version_id: UUID
) -> None:
    """解析任务使用：图构建失败只记录日志，不影响解析结果。

    在保存点内执行，失败时只回滚图相关的写入。
    """
    try:
        async with session.begin_nested():
            await build_version_relations(session, version_id)
    except Exception:
        logger.warning("graph_build_failed: %s", version_id, exc_info=True)


# 已有可靠条文的版本状态；上传、解析中和失败的版本没有
REBUILDABLE_STATUSES = ("parsed", "indexing", "ready", "published", "archived")


@dataclass(slots=True)
class RebuildResult:
    versions: int = 0
    relations: int = 0
    # 库中全部关系按类型的数量，以及其中尚未解析到库内制度的数量
    by_type: Counter[str] = field(default_factory=Counter)
    unresolved: int = 0


async def rebuild_relations(
    sessions: async_sessionmaker[AsyncSession],
    *,
    only_published: bool = False,
    document_id: UUID | None = None,
    on_progress: Callable[[int, int, UUID, int], None] | None = None,
) -> RebuildResult:
    """重建已有切片的版本的关系。每个版本独立事务，重复运行结果相同。

    用于关系功能上线前已入库的制度，以及修改识别规则之后。on_progress 收到
    (序号, 总数, 版本 ID, 该版本的关系数)。
    """
    statuses = ("published",) if only_published else REBUILDABLE_STATUSES
    async with sessions() as session, session.begin():
        query = select(DocumentVersion.id).where(DocumentVersion.status.in_(statuses))
        if document_id is not None:
            query = query.where(DocumentVersion.document_id == document_id)
        version_ids = list(
            await session.scalars(query.order_by(DocumentVersion.created_at))
        )
        index = TitleIndex(await GraphRepository(session).title_index_entries())

    result = RebuildResult()
    for number, version_id in enumerate(version_ids, start=1):
        async with sessions() as session, session.begin():
            count = await build_version_relations(session, version_id, index=index)
        result.versions += 1
        result.relations += count
        if on_progress is not None:
            on_progress(number, len(version_ids), version_id, count)

    async with sessions() as session, session.begin():
        rows = await session.execute(
            select(
                DocumentRelation.relation_type,
                DocumentRelation.target_document_id.is_(None),
                func.count(),
            ).group_by(
                DocumentRelation.relation_type,
                DocumentRelation.target_document_id.is_(None),
            )
        )
        for relation_type, unresolved, count in rows.all():
            result.by_type[relation_type] += count
            if unresolved:
                result.unresolved += count
    return result
