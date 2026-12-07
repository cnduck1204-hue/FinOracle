"""版本发布与下架。只有已发布版本进入用户检索；检索按已发布版本 ID 过滤向量。

发布时在同一事务中把原发布版本归档，数据库唯一约束保证每个制度最多一个已发布版本。
归档版本的切片与原件保留，供历史答案回溯；它的向量在提交后清理，失败不影响检索结果。
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.search_cache import invalidate_search_cache
from app.core.concurrency import run_sync_to_completion
from app.core.exceptions import AppException
from app.db.base import utc_now
from app.models.document import DocumentVersion
from app.models.import_job import ACTIVE_JOB_STATUSES, ImportJob
from app.models.user import User
from app.rag.indexing import VectorStore
from app.repositories.documents import DocumentRepository, DocumentVersionRepository
from app.repositories.import_jobs import ImportJobRepository
from app.schemas.ingestion import BatchPublishResponse, VersionResponse
from app.services.document_errors import version_state_conflict
from app.services.document_imports import delete_vectors_quietly, lock_idle_version
from app.services.document_library import version_response


async def publish_version(
    version_id: UUID, user: User, session: AsyncSession, store: VectorStore
) -> VersionResponse:
    """发布已向量化的版本，替换该制度当前的发布版本。"""
    async with session.begin():
        version = await lock_idle_version(session, version_id)
        if version.status != "ready":
            raise version_state_conflict("只能发布已完成向量化的版本")
        # 锁定制度，串行化同一制度的并发发布
        await DocumentRepository(session).get(version.document_id, for_update=True)
        versions = DocumentVersionRepository(session)
        current = await versions.get_published(version.document_id, for_update=True)
        replaced = current.id if current is not None else None
        if current is not None:
            current.status = "archived"
            # 先归档原版本，释放唯一约束占用的位置
            await session.flush()
        version.status = "published"
        version.published_at = utc_now()
        version.published_by = user.id
        await session.flush()
        latest = await ImportJobRepository(session).latest_for_version(version_id)
        response = version_response(version, latest)
    if replaced is not None:
        await _delete_archived_vectors(replaced, session, store)
    await invalidate_search_cache()
    return response


async def withdraw_version(
    version_id: UUID, session: AsyncSession, store: VectorStore
) -> VersionResponse:
    """下架已发布版本：不再进入检索。之后可批准重新向量化并再次发布。"""
    async with session.begin():
        version = await lock_idle_version(session, version_id)
        if version.status != "published":
            raise version_state_conflict("只能下架已发布的版本")
        version.status = "archived"
        await session.flush()
        latest = await ImportJobRepository(session).latest_for_version(version_id)
        response = version_response(version, latest)
    await _delete_archived_vectors(version_id, session, store)
    await invalidate_search_cache()
    return response


async def publish_all_ready(
    user: User, session: AsyncSession, store: VectorStore
) -> BatchPublishResponse:
    """一键发布全部待发布（ready 且无进行中任务）版本。

    同一制度若存在多个待发布版本，仅发布最新创建的一个，其余计入 skipped_count。
    """
    async with session.begin():
        has_active = (
            select(ImportJob.id)
            .where(
                ImportJob.version_id == DocumentVersion.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .exists()
        )
        rows = (
            await session.execute(
                select(DocumentVersion.id, DocumentVersion.document_id)
                .where(DocumentVersion.status == "ready", ~has_active)
                .order_by(DocumentVersion.created_at.desc(), DocumentVersion.id.desc())
            )
        ).all()

    seen_docs: set[UUID] = set()
    target_version_ids: list[UUID] = []
    skipped_count = 0
    for version_id, document_id in rows:
        if document_id in seen_docs:
            skipped_count += 1
            continue
        seen_docs.add(document_id)
        target_version_ids.append(version_id)

    published_ids: list[UUID] = []
    archived_ids: list[UUID] = []
    failed_count = 0

    for version_id in target_version_ids:
        try:
            async with session.begin():
                version = await lock_idle_version(session, version_id)
                if version.status != "ready":
                    skipped_count += 1
                    continue
                await DocumentRepository(session).get(
                    version.document_id, for_update=True
                )
                versions = DocumentVersionRepository(session)
                current = await versions.get_published(
                    version.document_id, for_update=True
                )
                replaced = current.id if current is not None else None
                if current is not None:
                    current.status = "archived"
                    await session.flush()
                version.status = "published"
                version.published_at = utc_now()
                version.published_by = user.id
                await session.flush()
            published_ids.append(version_id)
            if replaced is not None:
                archived_ids.append(replaced)
        except AppException:
            failed_count += 1

    for archived_id in archived_ids:
        await _delete_archived_vectors(archived_id, session, store)
    if published_ids:
        await invalidate_search_cache()

    return BatchPublishResponse(
        published_count=len(published_ids),
        skipped_count=skipped_count,
        failed_count=failed_count,
        published_version_ids=published_ids,
    )


async def _delete_archived_vectors(
    version_id: UUID, session: AsyncSession, store: VectorStore
) -> None:
    # 提交归档后可能已有人重新批准。重新锁定并检查状态，删除期间阻止批准创建索引任务。
    async with session.begin():
        version = await DocumentVersionRepository(session).get(
            version_id, for_update=True
        )
        if version is not None and version.status == "archived":
            await run_sync_to_completion(delete_vectors_quietly, store, version_id)
