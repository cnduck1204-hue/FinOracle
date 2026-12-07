"""制度关系的数据库访问。只有来源为已发布版本的关系对用户可见。"""

import re
from collections.abc import Collection, Iterable, Sequence
from typing import TypeVar
from uuid import UUID

from sqlalchemy import ColumnElement, Row, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.document import Document, DocumentChunk, DocumentVersion
from app.models.graph import DocumentRelation, RelationMention
from app.rag import DEFAULT_INGEST
from app.rag.models import DirectCitationHit, GraphExpansion
from app.rag.parsing.text_utils import compact

T = TypeVar("T")
# 自动生成、置信度低于它的关系建议优先复核
ATTENTION_CONFIDENCE = 70
# IN 子句的分批大小：SQLite 的绑定变量上限较低，MySQL 也不宜过长
_BATCH = 500


def _batches(items: Iterable[T]) -> Iterable[list[T]]:
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) == _BATCH:
            yield batch
            batch = []
    if batch:
        yield batch


class GraphRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def reset_for_reparse(self, version_id: UUID) -> None:
        """版本重新解析、旧切片被替换时调用：自动生成的关系全部作废，复核过的和手工的保留。

        保留下来的关系证据指向的切片已不存在，清除后等待重建时按新条文刷新。
        """
        await self.session.execute(
            delete(DocumentRelation).where(
                DocumentRelation.source_version_id == version_id,
                DocumentRelation.review_status == "auto",
                DocumentRelation.method != "manual",
            )
        )
        kept = select(DocumentRelation.id).where(
            DocumentRelation.source_version_id == version_id
        )
        await self.session.execute(
            delete(RelationMention).where(RelationMention.relation_id.in_(kept))
        )
        await self.session.execute(
            update(DocumentRelation)
            .where(DocumentRelation.source_version_id == version_id)
            .values(evidence_chunk_id=None)
        )

    async def replace_rule_relations(
        self,
        version_id: UUID,
        items: Sequence[tuple[DocumentRelation, Sequence[RelationMention]]],
    ) -> None:
        """用最新的规则抽取结果替换版本的关系；与调用方的其他写入在同一事务。

        - 自动生成的规则、模型关系整体替换；被规则关系取代的自动语义关系一并删除。
        - 管理员确认或驳回过的关系、手工添加的关系保留其结论，只按当前条文刷新证据。
          驳回的关系因此成为墓碑：同一制度不会因为重建而被重新识别出来。
        """
        existing = {
            row.target_key: row
            for row in await self.session.scalars(
                select(DocumentRelation).where(
                    DocumentRelation.source_version_id == version_id
                )
            )
        }
        fresh = {relation.target_key: (relation, m) for relation, m in items}
        stale = [
            row.id
            for key, row in existing.items()
            if row.review_status == "auto"
            and (
                row.method in ("rule", "llm")
                or (row.method == "semantic" and key in fresh)
            )
        ]
        for batch in _batches(stale):
            await self.session.execute(
                delete(DocumentRelation).where(DocumentRelation.id.in_(batch))
            )
        kept = {key: row for key, row in existing.items() if row.id not in set(stale)}

        inserted: list[tuple[DocumentRelation, Sequence[RelationMention]]] = []
        for key, (relation, mentions) in fresh.items():
            row = kept.get(key)
            if row is None:
                inserted.append((relation, mentions))
                continue
            row.evidence_chunk_id = relation.evidence_chunk_id
            row.excerpt = relation.excerpt
            row.mentions = relation.mentions
            row.article = relation.article
            await self.session.execute(
                delete(RelationMention).where(RelationMention.relation_id == row.id)
            )
            for mention in mentions:
                mention.relation_id = row.id
                self.session.add(mention)
        self.session.add_all([relation for relation, _ in inserted])
        await self.session.flush()
        for relation, mentions in inserted:
            for mention in mentions:
                mention.relation_id = relation.id
                self.session.add(mention)
        await self.session.flush()

    async def title_index_entries(self) -> list[tuple[UUID, str, list[str | None]]]:
        """全部制度的 (ID, 登记标题, 各版本文号)，供目标解析；含未发布的制度。"""
        documents = await self.session.execute(select(Document.id, Document.title))
        numbers: dict[UUID, list[str | None]] = {}
        rows = await self.session.execute(
            select(DocumentVersion.document_id, DocumentVersion.document_number).where(
                DocumentVersion.document_number.is_not(None)
            )
        )
        for document_id, number in rows.all():
            numbers.setdefault(document_id, []).append(number)
        return [
            (document_id, title, numbers.get(document_id, []))
            for document_id, title in documents.all()
        ]

    async def version_numbers(self, document_id: UUID) -> list[str]:
        rows = await self.session.scalars(
            select(DocumentVersion.document_number).where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.document_number.is_not(None),
            )
        )
        return list(rows)

    async def pending(
        self, keys: Collection[str], numbers: Collection[str]
    ) -> list[DocumentRelation]:
        """尚未解析到库内制度、且键或文号与给定值相同的关系。"""
        conditions: list[ColumnElement[bool]] = []
        if keys:
            conditions.append(DocumentRelation.target_key.in_(keys))
        if numbers:
            conditions.append(DocumentRelation.target_number.in_(numbers))
        if not conditions:
            return []
        rows = await self.session.scalars(
            select(DocumentRelation).where(
                DocumentRelation.target_document_id.is_(None), or_(*conditions)
            )
        )
        return list(rows)

    def _visible(self):
        return (
            select(DocumentRelation)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentRelation.source_version_id,
            )
            .where(
                DocumentVersion.status == "published",
                DocumentRelation.review_status != "rejected",
            )
        )

    async def visible_touching(
        self,
        document_ids: Collection[UUID],
        ghost_keys: Collection[str],
        types: Collection[str] | None,
    ) -> list[DocumentRelation]:
        """与这些制度、或这些“未收录”名称相连的可见关系。"""
        conditions: list[ColumnElement[bool]] = []
        if document_ids:
            conditions.append(DocumentRelation.source_document_id.in_(document_ids))
            conditions.append(DocumentRelation.target_document_id.in_(document_ids))
        if ghost_keys:
            conditions.append(DocumentRelation.target_key.in_(ghost_keys))
        if not conditions:
            return []
        statement = self._visible().where(or_(*conditions))
        if types:
            statement = statement.where(DocumentRelation.relation_type.in_(types))
        return list(
            (await self.session.scalars(statement.order_by(DocumentRelation.id))).all()
        )

    async def visible_from(
        self, source_ids: Collection[UUID] | None, types: Collection[str] | None
    ) -> list[DocumentRelation]:
        """来源在给定制度内的可见关系；source_ids 为 None 时取全部。"""
        statement = self._visible()
        if types:
            statement = statement.where(DocumentRelation.relation_type.in_(types))
        if source_ids is None:
            result = await self.session.scalars(statement.order_by(DocumentRelation.id))
            return list(result.all())
        found: list[DocumentRelation] = []
        for batch in _batches(source_ids):
            result = await self.session.scalars(
                statement.where(DocumentRelation.source_document_id.in_(batch))
            )
            found.extend(result.all())
        return sorted(found, key=lambda relation: relation.id)

    async def published_documents(
        self, document_ids: Collection[UUID]
    ) -> dict[UUID, tuple[Document, DocumentVersion]]:
        """这些制度中当前有已发布版本的，连同该版本。"""
        found: dict[UUID, tuple[Document, DocumentVersion]] = {}
        for batch in _batches(document_ids):
            rows = await self.session.execute(
                select(Document, DocumentVersion)
                .join(DocumentVersion, DocumentVersion.document_id == Document.id)
                .where(DocumentVersion.status == "published", Document.id.in_(batch))
            )
            for document, version in rows.all():
                found[document.id] = (document, version)
        return found

    async def visible_relation(self, relation_id: int) -> Row | None:
        """可见关系及其来源制度、来源版本；来源版本未发布时返回 None。"""
        result = await self.session.execute(
            select(DocumentRelation, Document, DocumentVersion)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentRelation.source_version_id,
            )
            .join(Document, Document.id == DocumentRelation.source_document_id)
            .where(
                DocumentRelation.id == relation_id,
                DocumentVersion.status == "published",
                DocumentRelation.review_status != "rejected",
            )
        )
        return result.first()

    # —— 模型复核 ——

    async def cue_candidates(self, cues: Sequence[str], limit: int) -> list[Row]:
        """类型是“引用”、但摘录里有废止、修订一类字眼的自动关系。(关系, 来源制度标题)"""
        in_excerpt = or_(*(DocumentRelation.excerpt.contains(cue) for cue in cues))
        in_mention = (
            select(RelationMention.id)
            .where(
                RelationMention.relation_id == DocumentRelation.id,
                or_(*(RelationMention.excerpt.contains(cue) for cue in cues)),
            )
            .exists()
        )
        result = await self.session.execute(
            select(DocumentRelation, Document.title)
            .join(Document, Document.id == DocumentRelation.source_document_id)
            .where(
                DocumentRelation.method == "rule",
                DocumentRelation.review_status == "auto",
                DocumentRelation.relation_type == "cites",
                or_(in_excerpt, in_mention),
            )
            .order_by(DocumentRelation.id)
            .limit(limit)
        )
        return list(result.all())

    async def unresolved_candidates(self, limit: int) -> list[Row]:
        """目标没有解析到库内制度的自动规则关系。(关系, 来源制度标题)"""
        result = await self.session.execute(
            select(DocumentRelation, Document.title)
            .join(Document, Document.id == DocumentRelation.source_document_id)
            .where(
                DocumentRelation.method == "rule",
                DocumentRelation.review_status == "auto",
                DocumentRelation.target_document_id.is_(None),
            )
            .order_by(DocumentRelation.id)
            .limit(limit)
        )
        return list(result.all())

    async def mention_excerpts(self, relation_id: int) -> list[str]:
        rows = await self.session.scalars(
            select(RelationMention.excerpt)
            .where(RelationMention.relation_id == relation_id)
            .order_by(RelationMention.ordinal)
        )
        return list(rows)

    # —— 语义相近 ——

    async def published_chunk_layout(self) -> list[Row]:
        """已发布版本的全部默认方案切片 (切片 ID, 制度 ID, 版本 ID)，按版本与顺序。"""
        result = await self.session.execute(
            select(
                DocumentChunk.id, DocumentChunk.document_id, DocumentChunk.version_id
            )
            .join(DocumentVersion, DocumentVersion.id == DocumentChunk.version_id)
            .where(
                DocumentVersion.status == "published",
                DocumentChunk.ingest == DEFAULT_INGEST,
            )
            .order_by(DocumentChunk.version_id, DocumentChunk.ordinal)
        )
        return list(result.all())

    async def document_titles(self, document_ids: Collection[UUID]) -> dict[UUID, str]:
        titles: dict[UUID, str] = {}
        for batch in _batches(document_ids):
            rows = await self.session.execute(
                select(Document.id, Document.title).where(Document.id.in_(batch))
            )
            titles.update({document_id: title for document_id, title in rows.all()})
        return titles

    async def stated_pairs(self) -> set[frozenset[UUID]]:
        """条文里写明、或管理员确认过关系的制度对（不含语义推断）。无方向。"""
        rows = await self.session.execute(
            select(
                DocumentRelation.source_document_id, DocumentRelation.target_document_id
            ).where(
                DocumentRelation.method != "semantic",
                DocumentRelation.target_document_id.is_not(None),
            )
        )
        return {frozenset((source, target)) for source, target in rows.all()}

    async def replace_semantic_relations(
        self, version_id: UUID, relations: Sequence[DocumentRelation]
    ) -> int:
        """替换版本自动生成的语义关系，返回实际写入的条数。

        管理员确认或驳回过的语义关系保留；同一对方已有任何别的关系行（条文写明的、
        手工的、被驳回的）时不再重复写入，由唯一约束保证每个来源版本对同一对方只有一行。
        """
        await self.session.execute(
            delete(DocumentRelation).where(
                DocumentRelation.source_version_id == version_id,
                DocumentRelation.method == "semantic",
                DocumentRelation.review_status == "auto",
            )
        )
        taken = set(
            await self.session.scalars(
                select(DocumentRelation.target_key).where(
                    DocumentRelation.source_version_id == version_id
                )
            )
        )
        # 不同的制度规范化后可能同名（“关于印发《X》的通知”与“X”），而唯一约束是按名称的：
        # 同一批里同名的只留靠前的那个，调用方把相似度高的排在前面
        fresh: list[DocumentRelation] = []
        for relation in relations:
            if relation.target_key in taken:
                continue
            taken.add(relation.target_key)
            fresh.append(relation)
        self.session.add_all(fresh)
        await self.session.flush()
        return len(fresh)

    # —— 条文级 ——

    async def mentions_of(self, relation_id: int) -> list[Row]:
        """一条关系的全部提及及其所在切片（切片已被替换时为 None），按条文顺序。"""
        result = await self.session.execute(
            select(RelationMention, DocumentChunk)
            .outerjoin(DocumentChunk, DocumentChunk.id == RelationMention.chunk_id)
            .where(RelationMention.relation_id == relation_id)
            .order_by(RelationMention.ordinal)
        )
        return list(result.all())

    async def outgoing_mentions(self, version_id: UUID) -> list[Row]:
        """版本里各处对其他制度的提及，只含未被驳回的关系。(提及, 关系)"""
        result = await self.session.execute(
            select(RelationMention, DocumentRelation)
            .join(DocumentRelation, DocumentRelation.id == RelationMention.relation_id)
            .where(
                DocumentRelation.source_version_id == version_id,
                DocumentRelation.review_status != "rejected",
                RelationMention.chunk_id.is_not(None),
            )
            .order_by(RelationMention.chunk_id, RelationMention.ordinal)
        )
        return list(result.all())

    async def incoming_mentions(
        self, document_id: UUID, *, with_article: bool = True
    ) -> list[Row]:
        """其他已发布制度对这部制度的提及。(提及, 关系, 来源制度, 提及所在切片)

        默认只含写明了引用哪一条的提及，供统计每一条被引用的次数。
        """
        statement = (
            select(RelationMention, DocumentRelation, Document, DocumentChunk)
            .join(DocumentRelation, DocumentRelation.id == RelationMention.relation_id)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentRelation.source_version_id,
            )
            .join(Document, Document.id == DocumentRelation.source_document_id)
            .outerjoin(DocumentChunk, DocumentChunk.id == RelationMention.chunk_id)
            .where(
                DocumentRelation.target_document_id == document_id,
                DocumentRelation.source_document_id != document_id,
                DocumentRelation.review_status != "rejected",
                DocumentVersion.status == "published",
            )
            .order_by(DocumentRelation.id, RelationMention.ordinal)
        )
        if with_article:
            statement = statement.where(RelationMention.cited_article.is_not(None))
        return list((await self.session.execute(statement)).all())

    # —— 管理员复核 ——

    async def get(
        self, relation_id: int, *, for_update: bool = False
    ) -> DocumentRelation | None:
        return await self.session.get(
            DocumentRelation,
            relation_id,
            populate_existing=True,
            with_for_update=for_update,
        )

    async def find(self, version_id: UUID, target_key: str) -> DocumentRelation | None:
        return await self.session.scalar(
            select(DocumentRelation).where(
                DocumentRelation.source_version_id == version_id,
                DocumentRelation.target_key == target_key,
            )
        )

    def _admin_filters(
        self,
        *,
        q: str | None,
        relation_type: str | None,
        method: str | None,
        review_status: str | None,
        max_confidence: int | None,
        unresolved: bool | None,
        target: type[Document],
    ) -> list[ColumnElement[bool]]:
        filters: list[ColumnElement[bool]] = []
        if relation_type:
            filters.append(DocumentRelation.relation_type == relation_type)
        if method:
            filters.append(DocumentRelation.method == method)
        if review_status:
            filters.append(DocumentRelation.review_status == review_status)
        if max_confidence is not None:
            filters.append(DocumentRelation.confidence <= max_confidence)
        if unresolved is not None:
            filters.append(
                DocumentRelation.target_document_id.is_(None)
                if unresolved
                else DocumentRelation.target_document_id.is_not(None)
            )
        if q:
            filters.append(
                or_(
                    Document.title.contains(q, autoescape=True),
                    DocumentRelation.target_title.contains(q, autoescape=True),
                    target.title.contains(q, autoescape=True),
                )
            )
        return filters

    async def list_admin(
        self,
        *,
        q: str | None,
        relation_type: str | None,
        method: str | None,
        review_status: str | None,
        max_confidence: int | None,
        unresolved: bool | None,
        offset: int,
        limit: int,
    ) -> tuple[list[Row], int]:
        """全部关系（含未发布版本发出的），待复核且置信度低的排在前面。

        返回 (关系, 来源制度, 来源版本, 目标制度或 None) 的行与总数。
        """
        target = aliased(Document)
        filters = self._admin_filters(
            q=q,
            relation_type=relation_type,
            method=method,
            review_status=review_status,
            max_confidence=max_confidence,
            unresolved=unresolved,
            target=target,
        )

        def joined(statement):
            return (
                statement.select_from(DocumentRelation)
                .join(
                    DocumentVersion,
                    DocumentVersion.id == DocumentRelation.source_version_id,
                )
                .join(Document, Document.id == DocumentRelation.source_document_id)
                .outerjoin(target, target.id == DocumentRelation.target_document_id)
                .where(*filters)
            )

        total = await self.session.scalar(
            joined(select(func.count(DocumentRelation.id)))
        )
        pending_first = case(
            (DocumentRelation.review_status == "auto", 0),
            (DocumentRelation.review_status == "confirmed", 1),
            else_=2,
        )
        rows = await self.session.execute(
            joined(select(DocumentRelation, Document, DocumentVersion, target))
            .order_by(
                pending_first, DocumentRelation.confidence, DocumentRelation.id.desc()
            )
            .offset(offset)
            .limit(limit)
        )
        return list(rows.all()), int(total or 0)

    async def confirm_auto_relations(
        self,
        *,
        q: str | None,
        relation_type: str | None,
        method: str | None,
        max_confidence: int | None,
        unresolved: bool | None,
        reviewed_by: UUID,
        reviewed_at,
    ) -> tuple[int, bool]:
        """批量确认符合筛选条件的待复核（auto）关系，返回 (确认条数, 是否影响检索缓存)。"""
        target = aliased(Document)
        filters = self._admin_filters(
            q=q,
            relation_type=relation_type,
            method=method,
            review_status="auto",
            max_confidence=max_confidence,
            unresolved=unresolved,
            target=target,
        )
        id_rows = (
            await self.session.execute(
                select(DocumentRelation.id, DocumentRelation.method)
                .join(
                    DocumentVersion,
                    DocumentVersion.id == DocumentRelation.source_version_id,
                )
                .join(Document, Document.id == DocumentRelation.source_document_id)
                .outerjoin(target, target.id == DocumentRelation.target_document_id)
                .where(*filters)
            )
        ).all()
        if not id_rows:
            return 0, False
        ids = [row[0] for row in id_rows]
        affects_search = any(row[1] != "semantic" for row in id_rows)
        updated = 0
        for batch in _batches(ids):
            result = await self.session.execute(
                update(DocumentRelation)
                .where(
                    DocumentRelation.id.in_(batch),
                    DocumentRelation.review_status == "auto",
                )
                .values(
                    review_status="confirmed",
                    reviewed_by=reviewed_by,
                    reviewed_at=reviewed_at,
                )
            )
            updated += int(result.rowcount or 0)
        return updated, affects_search

    async def admin_row(self, relation_id: int) -> Row | None:
        """一条关系及其来源制度、来源版本、目标制度（未解析时为 None）。"""
        target = aliased(Document)
        result = await self.session.execute(
            select(DocumentRelation, Document, DocumentVersion, target)
            .join(
                DocumentVersion,
                DocumentVersion.id == DocumentRelation.source_version_id,
            )
            .join(Document, Document.id == DocumentRelation.source_document_id)
            .outerjoin(target, target.id == DocumentRelation.target_document_id)
            .where(DocumentRelation.id == relation_id)
        )
        return result.first()

    async def summary(self) -> dict[str, dict[str, int]]:
        """按复核状态、方法、类型分组的数量，以及未解析、待关注的数量。"""
        counts: dict[str, dict[str, int]] = {}
        for name, column in (
            ("by_review", DocumentRelation.review_status),
            ("by_method", DocumentRelation.method),
            ("by_type", DocumentRelation.relation_type),
        ):
            rows = await self.session.execute(
                select(column, func.count()).group_by(column)
            )
            counts[name] = {key: int(count) for key, count in rows.all()}
        unresolved = await self.session.scalar(
            select(func.count()).where(DocumentRelation.target_document_id.is_(None))
        )
        attention = await self.session.scalar(
            select(func.count()).where(
                DocumentRelation.review_status == "auto",
                DocumentRelation.confidence < ATTENTION_CONFIDENCE,
            )
        )
        counts["other"] = {
            "unresolved": int(unresolved or 0),
            "attention": int(attention or 0),
        }
        return counts

    # —— 图谱增强检索（1 跳扩展） ——

    async def expansion_for_chunks(
        self,
        seed_chunk_ids: Sequence[int],
        allowed_version_ids: Sequence[UUID],
        *,
        max_related_versions: int = 8,
    ) -> GraphExpansion:
        """基于一阶段种子切片查 1 跳图谱扩展：直接被引用的目标条文 + 1 跳关联制度版本。

        仅采用来源为已发布版本、未被驳回、且非语义推断（method != 'semantic'，
        relation_type != 'related'）的关系；所有目标严格限定在 allowed_version_ids 内。
        """
        if not seed_chunk_ids or not allowed_version_ids:
            return GraphExpansion()

        seed_order = {chunk_id: idx for idx, chunk_id in enumerate(seed_chunk_ids)}
        seed_rows = (
            await self.session.execute(
                select(
                    DocumentChunk.id,
                    DocumentChunk.document_id,
                    DocumentChunk.version_id,
                ).where(
                    DocumentChunk.id.in_(seed_chunk_ids),
                    DocumentChunk.ingest == DEFAULT_INGEST,
                )
            )
        ).all()
        if not seed_rows:
            return GraphExpansion()

        seed_doc_ids = {doc_id for _, doc_id, _ in seed_rows}
        seed_version_ids = {ver_id for _, _, ver_id in seed_rows}

        allowed_set = set(allowed_version_ids)
        allowed_rows = (
            await self.session.execute(
                select(DocumentVersion.document_id, DocumentVersion.id).where(
                    DocumentVersion.id.in_(allowed_set),
                    DocumentVersion.status == "published",
                )
            )
        ).all()
        allowed_doc_to_version = {doc_id: ver_id for doc_id, ver_id in allowed_rows}
        if not allowed_doc_to_version:
            return GraphExpansion()

        explicit_types = ("repeals", "amends", "based_on", "cites")
        priority = {"repeals": 0, "amends": 1, "based_on": 2, "cites": 3}

        # 1. 种子切片直接提及的具体对方条文（RelationMention.cited_article）
        mention_rows = (
            await self.session.execute(
                select(
                    RelationMention.chunk_id,
                    RelationMention.relation_type,
                    RelationMention.cited_article,
                    DocumentRelation.target_document_id,
                )
                .join(
                    DocumentRelation,
                    DocumentRelation.id == RelationMention.relation_id,
                )
                .join(
                    DocumentVersion,
                    DocumentVersion.id == DocumentRelation.source_version_id,
                )
                .where(
                    RelationMention.chunk_id.in_(seed_chunk_ids),
                    RelationMention.cited_article.is_not(None),
                    DocumentVersion.status == "published",
                    DocumentRelation.review_status != "rejected",
                    DocumentRelation.method != "semantic",
                    DocumentRelation.relation_type.in_(explicit_types),
                    DocumentRelation.target_document_id.is_not(None),
                )
            )
        ).all()

        wanted_articles: list[tuple[int, int, str, UUID, str]] = []
        target_versions_needed: set[UUID] = set()
        for chunk_id, rel_type, cited_article, target_doc_id in mention_rows:
            if chunk_id is None or target_doc_id not in allowed_doc_to_version:
                continue
            head = _article_head(cited_article)
            if not head:
                continue
            target_ver_id = allowed_doc_to_version[target_doc_id]
            target_versions_needed.add(target_ver_id)
            wanted_articles.append(
                (
                    seed_order.get(chunk_id, 999),
                    priority.get(rel_type, 9),
                    rel_type,
                    target_ver_id,
                    head,
                )
            )

        direct_citations: list[DirectCitationHit] = []
        if wanted_articles and target_versions_needed:
            chunk_rows = (
                await self.session.execute(
                    select(
                        DocumentChunk.id,
                        DocumentChunk.version_id,
                        DocumentChunk.article,
                    )
                    .where(
                        DocumentChunk.version_id.in_(target_versions_needed),
                        DocumentChunk.ingest == DEFAULT_INGEST,
                    )
                    .order_by(DocumentChunk.ordinal)
                )
            ).all()
            article_chunks: dict[tuple[UUID, str], list[int]] = {}
            for c_id, v_id, art in chunk_rows:
                head = _article_head(art)
                if head:
                    article_chunks.setdefault((v_id, head), []).append(c_id)

            # 映射回触发的 seed_chunk_id（按种子排名与关系优先级排序）
            seed_by_order = {idx: cid for cid, idx in seed_order.items()}
            wanted_articles.sort(key=lambda item: (item[0], item[1]))
            seen_targets: set[int] = set()
            for s_ord, _, rel_type, target_ver_id, head in wanted_articles:
                s_chunk_id = seed_by_order.get(s_ord)
                if s_chunk_id is None:
                    continue
                for target_chunk_id in article_chunks.get((target_ver_id, head), ()):
                    if target_chunk_id in seen_targets:
                        continue
                    seen_targets.add(target_chunk_id)
                    direct_citations.append(
                        DirectCitationHit(
                            seed_chunk_id=s_chunk_id,
                            target_chunk_id=target_chunk_id,
                            relation_type=rel_type,
                        )
                    )

        # 2. 1 跳关联制度的已发布版本（出边全部显式关系 + 入边强关系 repeals/amends/based_on）
        outgoing = (
            await self.session.execute(
                select(
                    DocumentRelation.target_document_id,
                    DocumentRelation.relation_type,
                    DocumentRelation.confidence,
                )
                .join(
                    DocumentVersion,
                    DocumentVersion.id == DocumentRelation.source_version_id,
                )
                .where(
                    DocumentRelation.source_version_id.in_(seed_version_ids),
                    DocumentVersion.status == "published",
                    DocumentRelation.review_status != "rejected",
                    DocumentRelation.method != "semantic",
                    DocumentRelation.relation_type.in_(explicit_types),
                    DocumentRelation.target_document_id.is_not(None),
                )
            )
        ).all()

        incoming = (
            await self.session.execute(
                select(
                    DocumentRelation.source_version_id,
                    DocumentRelation.relation_type,
                    DocumentRelation.confidence,
                )
                .join(
                    DocumentVersion,
                    DocumentVersion.id == DocumentRelation.source_version_id,
                )
                .where(
                    DocumentRelation.target_document_id.in_(seed_doc_ids),
                    DocumentRelation.source_version_id.in_(allowed_set),
                    DocumentVersion.status == "published",
                    DocumentRelation.review_status != "rejected",
                    DocumentRelation.method != "semantic",
                    DocumentRelation.relation_type.in_(
                        ("repeals", "amends", "based_on")
                    ),
                )
            )
        ).all()

        ranked_versions: dict[UUID, tuple[int, int]] = {}
        for target_doc_id, rel_type, confidence in outgoing:
            ver_id = allowed_doc_to_version.get(target_doc_id)
            if ver_id is None or ver_id in seed_version_ids:
                continue
            rank_key = (priority.get(rel_type, 9), -int(confidence or 0))
            if ver_id not in ranked_versions or rank_key < ranked_versions[ver_id]:
                ranked_versions[ver_id] = rank_key

        for source_ver_id, rel_type, confidence in incoming:
            if source_ver_id in seed_version_ids or source_ver_id not in allowed_set:
                continue
            # 入边优先级略低于同类型出边，优先回溯上位法与直接援引
            rank_key = (priority.get(rel_type, 9) + 1, -int(confidence or 0))
            if (
                source_ver_id not in ranked_versions
                or rank_key < ranked_versions[source_ver_id]
            ):
                ranked_versions[source_ver_id] = rank_key

        related_version_ids = tuple(
            ver_id
            for ver_id, _ in sorted(
                ranked_versions.items(), key=lambda item: (item[1], str(item[0]))
            )[:max_related_versions]
        )
        return GraphExpansion(
            direct_citations=tuple(direct_citations),
            related_version_ids=related_version_ids,
        )


_ARTICLE_HEAD_RE = re.compile(r"^第[^条]+条")


def _article_head(article: str | None) -> str | None:
    if not article:
        return None
    match = _ARTICLE_HEAD_RE.match(compact(article))
    return match[0] if match else None
