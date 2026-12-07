"""增量采集仓储：数据源配置、运行队列认领/续租与单条 URL 状态。"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Row, and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models.crawler import (
    ACTIVE_CRAWL_RUN_STATUSES,
    CrawlItem,
    CrawlRun,
    CrawlSource,
)


class CrawlSourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, source: CrawlSource) -> None:
        self.session.add(source)
        await self.session.flush()

    async def get(
        self, source_id: UUID, *, for_update: bool = False
    ) -> CrawlSource | None:
        return await self.session.get(
            CrawlSource,
            source_id,
            populate_existing=True,
            with_for_update=for_update,
        )

    async def get_by_name(self, name: str) -> CrawlSource | None:
        return await self.session.scalar(
            select(CrawlSource).where(CrawlSource.name == name)
        )

    async def list_all(self) -> list[CrawlSource]:
        result = await self.session.scalars(
            select(CrawlSource).order_by(CrawlSource.created_at.desc(), CrawlSource.id)
        )
        return list(result.all())

    async def delete(self, source: CrawlSource) -> None:
        await self.session.delete(source)
        await self.session.flush()

    async def list_due_sources(self, now: datetime) -> list[CrawlSource]:
        """查询已启用、配置了定时周期且已到期的数据源。"""
        result = await self.session.scalars(
            select(CrawlSource)
            .where(
                CrawlSource.enabled.is_(True),
                CrawlSource.schedule_interval_minutes.is_not(None),
                CrawlSource.next_run_at.is_not(None),
                CrawlSource.next_run_at <= now,
            )
            .order_by(CrawlSource.next_run_at.asc(), CrawlSource.id)
        )
        return list(result.all())


_RUN_WITH_SOURCE = select(CrawlRun, CrawlSource.name).join(
    CrawlSource, CrawlSource.id == CrawlRun.source_id
)


class CrawlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, run: CrawlRun) -> None:
        self.session.add(run)
        await self.session.flush()

    async def get(
        self, run_id: UUID, *, for_update: bool = False
    ) -> CrawlRun | None:
        return await self.session.get(
            CrawlRun,
            run_id,
            populate_existing=True,
            with_for_update=for_update,
        )

    async def get_owned(self, run_id: UUID, worker_id: str) -> CrawlRun | None:
        return await self.session.scalar(
            select(CrawlRun)
            .where(
                CrawlRun.id == run_id,
                CrawlRun.status == "running",
                CrawlRun.locked_by == worker_id,
            )
            .with_for_update()
        )

    async def get_active_for_source(self, source_id: UUID) -> CrawlRun | None:
        return await self.session.scalar(
            select(CrawlRun)
            .where(
                CrawlRun.source_id == source_id,
                CrawlRun.status.in_(ACTIVE_CRAWL_RUN_STATUSES),
            )
            .order_by(CrawlRun.created_at.desc(), CrawlRun.id)
            .limit(1)
        )

    async def get_with_source(self, run_id: UUID) -> Row | None:
        result = await self.session.execute(
            _RUN_WITH_SOURCE.where(CrawlRun.id == run_id)
        )
        return result.first()

    async def list_page(
        self,
        *,
        source_id: UUID | None,
        status: str | None,
        offset: int,
        limit: int,
    ) -> tuple[list[Row], int]:
        filters = []
        if source_id is not None:
            filters.append(CrawlRun.source_id == source_id)
        if status:
            filters.append(CrawlRun.status == status)
        total = await self.session.scalar(
            select(func.count()).select_from(CrawlRun).where(*filters)
        )
        result = await self.session.execute(
            _RUN_WITH_SOURCE.where(*filters)
            .order_by(CrawlRun.created_at.desc(), CrawlRun.id)
            .offset(offset)
            .limit(limit)
        )
        return list(result.all()), int(total or 0)

    async def claim_next(
        self, *, worker_id: str, now: datetime, lease_seconds: float
    ) -> CrawlRun | None:
        """认领一个待执行的采集任务（优先接管租约已过期的运行中任务）。"""
        run = await self._lock_first(
            and_(CrawlRun.status == "running", CrawlRun.lease_expires_at < now),
            CrawlRun.lease_expires_at,
        ) or await self._lock_first(
            CrawlRun.status == "queued",
            CrawlRun.created_at,
        )
        if run is None:
            return None
        run.status = "running"
        run.locked_by = worker_id
        run.lease_expires_at = now + timedelta(seconds=lease_seconds)
        run.started_at = now
        run.finished_at = None
        run.error_message = None
        source = await self.session.get(CrawlSource, run.source_id)
        if source is not None:
            source.last_status = "running"
        await self.session.flush()
        return run

    async def renew_lease(
        self,
        run_id: UUID,
        *,
        worker_id: str,
        now: datetime,
        lease_seconds: float,
    ) -> bool:
        result = await self.session.execute(
            update(CrawlRun)
            .where(
                CrawlRun.id == run_id,
                CrawlRun.status == "running",
                CrawlRun.locked_by == worker_id,
            )
            .values(lease_expires_at=now + timedelta(seconds=lease_seconds))
        )
        return (result.rowcount or 0) > 0

    async def _lock_first(
        self,
        condition: ColumnElement[bool],
        order_by: InstrumentedAttribute[datetime | None]
        | InstrumentedAttribute[datetime],
    ) -> CrawlRun | None:
        return await self.session.scalar(
            select(CrawlRun)
            .where(condition)
            .order_by(order_by.asc(), CrawlRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )


class CrawlItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_source_url(
        self, source_id: UUID, url_hash: str
    ) -> CrawlItem | None:
        return await self.session.scalar(
            select(CrawlItem).where(
                CrawlItem.source_id == source_id,
                CrawlItem.url_hash == url_hash,
            )
        )

    async def list_known_urls(self, source_id: UUID) -> set[str]:
        """返回该数据源已成功采集过（非失败且已记录指纹）的下载地址集合，供增量跳过。"""
        rows = await self.session.scalars(
            select(CrawlItem.download_url).where(
                CrawlItem.source_id == source_id,
                CrawlItem.last_status != "failed",
                CrawlItem.last_sha256.is_not(None),
            )
        )
        return {url for url in rows if url}

    async def add(self, item: CrawlItem) -> None:
        self.session.add(item)
        await self.session.flush()

    async def list_for_run(
        self, run_id: UUID, *, offset: int = 0, limit: int = 200
    ) -> tuple[list[CrawlItem], int]:
        total = await self.session.scalar(
            select(func.count())
            .select_from(CrawlItem)
            .where(CrawlItem.last_run_id == run_id)
        )
        result = await self.session.scalars(
            select(CrawlItem)
            .where(CrawlItem.last_run_id == run_id)
            .order_by(CrawlItem.updated_at.desc(), CrawlItem.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.all()), int(total or 0)
