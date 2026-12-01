"""制度关系的数据库访问。只有来源为已发布版本的关系对用户可见。"""

from collections.abc import Collection, Iterable, Sequence
from typing import TypeVar
from uuid import UUID

from sqlalchemy import ColumnElement, Row, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentVersion
from app.models.graph import DocumentRelation

T = TypeVar("T")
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

    async def delete_for_version(self, version_id: UUID) -> None:
        await self.session.execute(
            delete(DocumentRelation).where(
                DocumentRelation.source_version_id == version_id
            )
        )

    async def replace_for_version(
        self, version_id: UUID, relations: Sequence[DocumentRelation]
    ) -> None:
        """整体替换版本的关系；与调用方的其他写入在同一事务。"""
        await self.delete_for_version(version_id)
        self.session.add_all(relations)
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
            .where(DocumentVersion.status == "published")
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
            )
        )
        return result.first()
