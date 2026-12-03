"""增量采集后台调度与执行循环：定时入队到期采集源，认领并执行同步任务。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import utc_now
from app.models.crawler import CrawlRun
from app.repositories.crawler import CrawlRunRepository, CrawlSourceRepository
from app.services.crawler_sync import FetcherFactory, execute_crawl_run
from app.storage import ObjectStorage

logger = logging.getLogger(__name__)

CRAWL_HEARTBEAT_SECONDS = 15.0


class CrawlScheduler:
    """运行在 worker 进程内的并发调度器：负责定时创建同步任务与认领执行。"""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage: ObjectStorage,
        *,
        worker_id: str | None = None,
        poll_seconds: float = 2.0,
        lease_seconds: float = 180.0,
        heartbeat_seconds: float = CRAWL_HEARTBEAT_SECONDS,
        fetcher_factory: FetcherFactory | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.sessions = sessions
        self.storage = storage
        self.worker_id = worker_id or (
            f"crawl-{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
        )
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.fetcher_factory = fetcher_factory
        self.clock = clock

    async def enqueue_due_sources(self) -> int:
        """为已启用且到达下次同步时间的采集源创建定时同步任务。"""
        now = self.clock()
        enqueued = 0
        async with self.sessions() as session, session.begin():
            sources_repo = CrawlSourceRepository(session)
            runs_repo = CrawlRunRepository(session)
            due_sources = await sources_repo.list_due_sources(now)
            for source in due_sources:
                locked = await sources_repo.get(source.id, for_update=True)
                if (
                    locked is None
                    or not locked.enabled
                    or locked.schedule_interval_minutes is None
                    or locked.next_run_at is None
                    or locked.next_run_at > now
                ):
                    continue
                locked.next_run_at = now + timedelta(
                    minutes=locked.schedule_interval_minutes
                )
                if await runs_repo.get_active_for_source(locked.id) is not None:
                    continue
                run = CrawlRun(
                    source_id=locked.id,
                    trigger="scheduled",
                    status="queued",
                )
                await runs_repo.add(run)
                locked.last_status = "queued"
                enqueued += 1
        return enqueued

    async def run_once(self) -> bool:
        """检查定时源并尝试认领执行一个采集任务。有任务执行返回 True。"""
        await self.enqueue_due_sources()
        now = self.clock()
        async with self.sessions() as session, session.begin():
            run = await CrawlRunRepository(session).claim_next(
                worker_id=self.worker_id,
                now=now,
                lease_seconds=self.lease_seconds,
            )
            if run is None:
                return False
            run_id = run.id

        await self._execute_with_heartbeat(run_id)
        return True

    async def _execute_with_heartbeat(self, run_id: UUID) -> None:
        done = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat_loop(run_id, done))
        try:
            await execute_crawl_run(
                run_id,
                self.sessions,
                self.storage,
                fetcher_factory=self.fetcher_factory,
                clock=self.clock,
            )
        finally:
            done.set()
            await heartbeat

    async def _heartbeat_loop(self, run_id: UUID, done: asyncio.Event) -> None:
        interval = max(1.0, min(self.heartbeat_seconds, self.lease_seconds / 3))
        while not done.is_set():
            try:
                await asyncio.wait_for(done.wait(), timeout=interval)
                return
            except TimeoutError:
                pass
            try:
                async with self.sessions() as session, session.begin():
                    renewed = await CrawlRunRepository(session).renew_lease(
                        run_id,
                        worker_id=self.worker_id,
                        now=self.clock(),
                        lease_seconds=self.lease_seconds,
                    )
                    if not renewed:
                        return
            except Exception:
                logger.warning(
                    "crawl_lease_renew_failed run_id=%s", run_id, exc_info=True
                )

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("crawl_scheduler_started worker_id=%s", self.worker_id)
        try:
            while not stop.is_set():
                try:
                    worked = await self.run_once()
                except Exception:
                    logger.exception("crawl_scheduler_tick_failed")
                    worked = False
                if not worked:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
        finally:
            logger.info("crawl_scheduler_stopped worker_id=%s", self.worker_id)
