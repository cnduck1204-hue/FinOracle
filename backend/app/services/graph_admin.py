"""制度关系的人工复核：确认、驳回、改类型或目标、手工添加与删除。

复核结论在重建关系时保留（见 GraphRepository.replace_rule_relations），所以这里的改动
不会被下一次解析或重建覆盖。
"""

from uuid import UUID

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.search_cache import invalidate_search_cache
from app.db.base import utc_now
from app.graph import canonical_key
from app.models.document import Document
from app.models.graph import DocumentRelation
from app.models.user import User
from app.repositories.documents import DocumentRepository, DocumentVersionRepository
from app.repositories.graph import GraphRepository
from app.schemas.graph_admin import (
    AdminRelation,
    AdminRelationPage,
    AdminRelationSource,
    DuplicateDocument,
    DuplicateGroup,
    DuplicateGroups,
    GraphSummary,
    RelationBatchConfirm,
    RelationBatchConfirmResponse,
    RelationCreate,
    RelationReview,
)
from app.services.document_errors import (
    document_not_found,
    relation_exists,
    relation_invalid,
    relation_not_deletable,
    relation_not_found,
    relation_source_unpublished,
)


def _admin_relation(row: Row, published_targets: set[UUID]) -> AdminRelation:
    relation, source, version, target = row
    return AdminRelation(
        id=relation.id,
        relation_type=relation.relation_type,
        method=relation.method,
        review_status=relation.review_status,
        confidence=relation.confidence,
        mentions=relation.mentions,
        article=relation.article,
        source=AdminRelationSource(
            document_id=source.id,
            title=source.title,
            version_id=version.id,
            published=version.status == "published",
        ),
        target_title=relation.target_title,
        target_number=relation.target_number,
        target_document_id=relation.target_document_id,
        target_document_title=target.title if target is not None else None,
        target_published=relation.target_document_id in published_targets,
        excerpt=relation.excerpt,
        chunk_id=relation.evidence_chunk_id,
        reviewed_at=relation.reviewed_at,
    )


async def _present(repository: GraphRepository, rows: list[Row]) -> list[AdminRelation]:
    published = await repository.published_documents(
        {row[0].target_document_id for row in rows if row[0].target_document_id}
    )
    return [_admin_relation(row, set(published)) for row in rows]


async def list_relations(
    session: AsyncSession,
    *,
    page: int,
    page_size: int,
    q: str | None,
    relation_type: str | None,
    method: str | None,
    review_status: str | None,
    max_confidence: int | None,
    unresolved: bool | None,
) -> AdminRelationPage:
    async with session.begin():
        repository = GraphRepository(session)
        rows, total = await repository.list_admin(
            q=q.strip() if q else None,
            relation_type=relation_type,
            method=method,
            review_status=review_status,
            max_confidence=max_confidence,
            unresolved=unresolved,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
        return AdminRelationPage(
            items=await _present(repository, rows),
            total=total,
            page=page,
            page_size=page_size,
        )


async def _one(session: AsyncSession, relation_id: int) -> AdminRelation:
    repository = GraphRepository(session)
    row = await repository.admin_row(relation_id)
    if row is None:
        raise relation_not_found()
    return (await _present(repository, [row]))[0]


async def review_relation(
    relation_id: int, payload: RelationReview, user: User, session: AsyncSession
) -> AdminRelation:
    async with session.begin():
        repository = GraphRepository(session)
        relation = await repository.get(relation_id, for_update=True)
        if relation is None:
            raise relation_not_found()
        fields = payload.model_fields_set

        if "target_document_id" in fields:
            if payload.target_document_id is None:
                relation.target_document_id = None
            else:
                if payload.target_document_id == relation.source_document_id:
                    raise relation_invalid("关系的两端不能是同一部制度")
                if (
                    await DocumentRepository(session).get(payload.target_document_id)
                    is None
                ):
                    raise document_not_found()
                relation.target_document_id = payload.target_document_id
        if "relation_type" in fields and payload.relation_type is not None:
            relation.relation_type = payload.relation_type

        status = payload.review_status
        if status is None:
            # 改了类型或目标就是人工结论
            status = "confirmed"
        relation.review_status = status
        if status == "auto":
            relation.reviewed_by, relation.reviewed_at = None, None
        else:
            relation.reviewed_by, relation.reviewed_at = user.id, utc_now()
        await session.flush()
        affects_search = relation.method != "semantic"
        result = await _one(session, relation_id)
    if affects_search:
        await invalidate_search_cache()
    return result


async def confirm_all_relations(
    payload: RelationBatchConfirm, user: User, session: AsyncSession
) -> RelationBatchConfirmResponse:
    """批量确认符合筛选条件的待复核关系；已驳回与已确认关系不受影响。"""
    async with session.begin():
        confirmed_count, affects_search = await GraphRepository(
            session
        ).confirm_auto_relations(
            q=payload.q.strip() if payload.q else None,
            relation_type=payload.relation_type,
            method=payload.method,
            max_confidence=payload.max_confidence,
            unresolved=payload.unresolved,
            reviewed_by=user.id,
            reviewed_at=utc_now(),
        )
    if confirmed_count > 0 and affects_search:
        await invalidate_search_cache()
    return RelationBatchConfirmResponse(confirmed_count=confirmed_count)


async def create_relation(
    payload: RelationCreate, user: User, session: AsyncSession
) -> AdminRelation:
    if payload.source_document_id == payload.target_document_id:
        raise relation_invalid("关系的两端不能是同一部制度")
    async with session.begin():
        documents = DocumentRepository(session)
        target: Document | None = await documents.get(payload.target_document_id)
        if target is None or await documents.get(payload.source_document_id) is None:
            raise document_not_found()
        version = await DocumentVersionRepository(session).get_published(
            payload.source_document_id
        )
        if version is None:
            raise relation_source_unpublished()

        repository = GraphRepository(session)
        key = canonical_key(target.title)[:255]
        if await repository.find(version.id, key) is not None:
            raise relation_exists()
        relation = DocumentRelation(
            source_version_id=version.id,
            source_document_id=payload.source_document_id,
            target_document_id=target.id,
            target_title=target.title[:512],
            target_key=key,
            relation_type=payload.relation_type,
            method="manual",
            confidence=100,
            review_status="confirmed",
            reviewed_by=user.id,
            reviewed_at=utc_now(),
        )
        session.add(relation)
        await session.flush()
        affects_search = relation.relation_type != "related"
        result = await _one(session, relation.id)
    if affects_search:
        await invalidate_search_cache()
    return result


async def delete_relation(relation_id: int, session: AsyncSession) -> None:
    async with session.begin():
        relation = await GraphRepository(session).get(relation_id, for_update=True)
        if relation is None:
            raise relation_not_found()
        if relation.method != "manual":
            raise relation_not_deletable()
        affects_search = relation.method != "semantic"
        await session.delete(relation)
    if affects_search:
        await invalidate_search_cache()


async def _duplicate_groups(session: AsyncSession) -> list[DuplicateGroup]:
    groups: dict[str, list[DuplicateDocument]] = {}
    for document, version in await DocumentVersionRepository(
        session
    ).list_published_with_documents():
        key = canonical_key(document.title)
        if not key:
            continue
        groups.setdefault(key, []).append(
            DuplicateDocument(
                document_id=document.id,
                title=document.title,
                file_name=version.file_name,
                chunk_count=version.chunk_count,
                document_number=version.document_number,
                published_at=version.published_at,
            )
        )
    return [
        DuplicateGroup(
            title=documents[0].title,
            documents=sorted(
                documents,
                key=lambda item: (str(item.published_at), str(item.document_id)),
            ),
        )
        for documents in sorted(
            (found for found in groups.values() if len(found) > 1),
            key=lambda found: (-len(found), found[0].title),
        )
    ]


async def duplicates(session: AsyncSession) -> DuplicateGroups:
    """同名的已发布制度：多半是同一份文件被导入了多次。只列出，不替管理员删除。"""
    async with session.begin():
        return DuplicateGroups(groups=await _duplicate_groups(session))


async def summary(session: AsyncSession) -> GraphSummary:
    async with session.begin():
        counts = await GraphRepository(session).summary()
        duplicate_groups = len(await _duplicate_groups(session))
    return GraphSummary(
        total=sum(counts["by_review"].values()),
        by_review=counts["by_review"],
        by_method=counts["by_method"],
        by_type=counts["by_type"],
        unresolved=counts["other"]["unresolved"],
        needs_attention=counts["other"]["attention"],
        duplicate_groups=duplicate_groups,
    )
