"""增量同步服务与后台调度器单元测试：新增、未变更跳过、内容更新新版本与定时调度。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.crawler import CrawlConfig, FetchResult
from app.db.base import Base, utc_now
from app.models.crawler import CrawlItem, CrawlRun, CrawlSource
from app.models.document import Document, DocumentVersion
from app.models.import_job import ImportJob
from app.services.crawler_sync import execute_crawl_run
from app.storage.base import ObjectInfo, ObjectStorage
from app.worker.crawl import CrawlScheduler

PDF_V1 = b"%PDF-1.4\n% version 1\n%%EOF\n"
PDF_V2 = b"%PDF-1.4\n% version 2 updated content\n%%EOF\n"


class _MemoryStorage(ObjectStorage):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def ensure_bucket(self) -> None:
        pass

    def put_file(
        self, key: str, path: Path, *, content_type: str | None = None
    ) -> None:
        self.objects[key] = path.read_bytes()

    def download_file(self, key: str, path: Path) -> None:
        path.write_bytes(self.objects[key])

    def open_object(self, key: str):
        data = self.objects[key]
        return ObjectInfo(key=key, size=len(data), content_type="application/pdf"), iter(
            [data]
        )

    def stat(self, key: str) -> ObjectInfo | None:
        if key not in self.objects:
            return None
        return ObjectInfo(
            key=key, size=len(self.objects[key]), content_type="application/pdf"
        )

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        for k in [k for k in self.objects if k.startswith(prefix)]:
            self.objects.pop(k, None)


class _ScriptedFetcher:
    def __init__(self, responses: dict[str, FetchResult]) -> None:
        self.responses = responses

    def get(self, url: str, *, robots: bool = True) -> FetchResult:
        return self.responses[url]


@asynccontextmanager
async def _open_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    storage = _MemoryStorage()
    try:
        yield sessions, storage
    finally:
        await engine.dispose()


def test_incremental_sync_creates_skips_and_updates_versions():
    async def scenario():
        async with _open_env() as (sessions, storage):
            seed = "https://investor.szse.cn/lawrules/index.html"
            pdf_url = "https://investor.szse.cn/lawrules/rule1.pdf"
            html_body = (
                f'<html><body><a href="{pdf_url}">证券交易管理办法</a></body></html>'.encode()
            )

            source_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="测试深交所源",
                        adapter="generic",
                        enabled=True,
                        allowed_hosts=["investor.szse.cn"],
                        seeds=[seed],
                        link_pattern=r"\.pdf($|\?)",
                        max_depth=1,
                        max_tasks=10,
                        interval_seconds=0,
                        default_issuer="深圳证券交易所",
                        default_category="证券法规",
                        default_tags=["深交所"],
                    )
                )

            def make_fetcher(pdf_bytes: bytes):
                def _factory(_cfg: CrawlConfig):
                    return _ScriptedFetcher(
                        {
                            seed: FetchResult(
                                body=html_body,
                                final_url=seed,
                                headers={"Content-Type": "text/html; charset=utf-8"},
                                encoding="utf-8",
                            ),
                            pdf_url: FetchResult(
                                body=pdf_bytes,
                                final_url=pdf_url,
                                headers={"Content-Type": "application/pdf"},
                                encoding="utf-8",
                            ),
                        }
                    )

                return _factory

            # 1. 首次运行：创建新制度 + 版本（待审核草稿）+ parse 任务
            run1_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run1_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run1_id, sessions, storage, fetcher_factory=make_fetcher(PDF_V1)
            )

            async with sessions() as session:
                run1 = await session.get(CrawlRun, run1_id)
                assert run1 is not None
                assert run1.status == "succeeded"
                assert (
                    run1.created_count,
                    run1.updated_count,
                    run1.unchanged_count,
                ) == (1, 0, 0)
                docs = list((await session.scalars(select(Document))).all())
                assert len(docs) == 1
                assert docs[0].title == "证券交易管理办法"
                assert docs[0].issuer == "深圳证券交易所"
                assert docs[0].category == "证券法规"
                versions = list((await session.scalars(select(DocumentVersion))).all())
                assert len(versions) == 1
                assert versions[0].status == "uploaded"
                assert versions[0].validity_status == "unknown"
                assert versions[0].download_url == pdf_url
                assert versions[0].object_key in storage.objects
                jobs = list((await session.scalars(select(ImportJob))).all())
                assert len(jobs) == 1
                assert jobs[0].kind == "parse"

            # 2. 二次运行相同内容：跳过不建新版本
            run2_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run2_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run2_id, sessions, storage, fetcher_factory=make_fetcher(PDF_V1)
            )

            async with sessions() as session:
                run2 = await session.get(CrawlRun, run2_id)
                assert run2 is not None
                assert (
                    run2.created_count,
                    run2.updated_count,
                    run2.unchanged_count,
                ) == (0, 0, 1)
                assert len(list((await session.scalars(select(Document))).all())) == 1
                assert (
                    len(list((await session.scalars(select(DocumentVersion))).all()))
                    == 1
                )
                assert len(list((await session.scalars(select(ImportJob))).all())) == 1

            # 3. 三次运行原件变更：同一制度下创建新版本与新 parse 任务
            run3_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run3_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run3_id, sessions, storage, fetcher_factory=make_fetcher(PDF_V2)
            )

            async with sessions() as session:
                run3 = await session.get(CrawlRun, run3_id)
                assert run3 is not None
                assert (
                    run3.created_count,
                    run3.updated_count,
                    run3.unchanged_count,
                ) == (0, 1, 0)
                assert len(list((await session.scalars(select(Document))).all())) == 1
                assert (
                    len(list((await session.scalars(select(DocumentVersion))).all()))
                    == 2
                )
                assert len(list((await session.scalars(select(ImportJob))).all())) == 2
                item = await session.scalar(select(CrawlItem))
                assert item is not None
                assert item.last_status == "updated"

    asyncio.run(scenario())


def test_scheduler_enqueues_due_source_and_executes():
    async def scenario():
        async with _open_env() as (sessions, storage):
            now = utc_now()
            seed = "https://investor.szse.cn/lawrules/index.html"
            pdf_url = "https://investor.szse.cn/lawrules/auto.pdf"
            html_body = f'<a href="{pdf_url}">定时同步规则</a>'.encode()

            source_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="定时源",
                        adapter="generic",
                        enabled=True,
                        allowed_hosts=["investor.szse.cn"],
                        seeds=[seed],
                        link_pattern=r"\.pdf$",
                        max_depth=1,
                        max_tasks=10,
                        interval_seconds=0,
                        schedule_interval_minutes=60,
                        next_run_at=now - timedelta(minutes=1),
                    )
                )

            scheduler = CrawlScheduler(
                sessions,
                storage,
                clock=lambda: now,
                fetcher_factory=lambda _cfg: _ScriptedFetcher(
                    {
                        seed: FetchResult(
                            body=html_body,
                            final_url=seed,
                            headers={"Content-Type": "text/html"},
                            encoding="utf-8",
                        ),
                        pdf_url: FetchResult(
                            body=PDF_V1,
                            final_url=pdf_url,
                            headers={"Content-Type": "application/pdf"},
                            encoding="utf-8",
                        ),
                    }
                ),
            )

            worked = await scheduler.run_once()
            assert worked is True

            async with sessions() as session:
                source = await session.get(CrawlSource, source_id)
                assert source is not None
                assert source.last_status == "succeeded"
                assert source.next_run_at == now + timedelta(minutes=60)
                runs = list((await session.scalars(select(CrawlRun))).all())
                assert len(runs) == 1
                assert runs[0].trigger == "scheduled"
                assert runs[0].status == "succeeded"
                assert runs[0].created_count == 1

    asyncio.run(scenario())
