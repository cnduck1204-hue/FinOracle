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


def test_cross_source_title_dedup_and_readable_filename():
    async def scenario():
        async with _open_env() as (sessions, storage):
            seed = "https://investor.szse.cn/lawrules/index.html"
            pdf_aml = "https://investor.szse.cn/lawrules/P020250519327402777114.pdf"
            pdf_trial = "https://investor.szse.cn/lawrules/P020240802338191843499.pdf"
            html_body = (
                f'<html><body>'
                f'<a href="{pdf_aml}">中华人民共和国反洗钱法（2024年修订）</a>'
                f'<a href="{pdf_trial}">商业银行资本管理办法（试行）</a>'
                f'</body></html>'
            ).encode()

            manual_aml_id = uuid4()
            manual_cap_id = uuid4()
            source_id = uuid4()
            async with sessions() as session, session.begin():
                # 库内已存在手工导入的《反洗钱法》和《商业银行资本管理办法》
                session.add(
                    Document(
                        id=manual_aml_id,
                        title="中华人民共和国反洗钱法",
                        issuer="全国人民代表大会常务委员会",
                        category="通用监管",
                    )
                )
                session.add(
                    Document(
                        id=manual_cap_id,
                        title="商业银行资本管理办法",
                        issuer="国家金融监督管理总局",
                        category="银行业",
                    )
                )
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="深交所法律",
                        adapter="generic",
                        enabled=True,
                        allowed_hosts=["investor.szse.cn"],
                        seeds=[seed],
                        link_pattern=r"\.pdf($|\?)",
                        max_depth=1,
                        max_tasks=10,
                        interval_seconds=0,
                    )
                )

            run_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run_id, source_id=source_id, trigger="manual"))

            await execute_crawl_run(
                run_id,
                sessions,
                storage,
                fetcher_factory=lambda _cfg: _ScriptedFetcher(
                    {
                        seed: FetchResult(
                            body=html_body,
                            final_url=seed,
                            headers={"Content-Type": "text/html; charset=utf-8"},
                            encoding="utf-8",
                        ),
                        pdf_aml: FetchResult(
                            body=PDF_V1,
                            final_url=pdf_aml,
                            headers={"Content-Type": "application/pdf"},
                            encoding="utf-8",
                        ),
                        pdf_trial: FetchResult(
                            body=PDF_V2,
                            final_url=pdf_trial,
                            headers={"Content-Type": "application/pdf"},
                            encoding="utf-8",
                        ),
                    }
                ),
            )

            async with sessions() as session:
                run = await session.get(CrawlRun, run_id)
                assert run is not None
                # 《反洗钱法（2024年修订）》应挂到已有制度（updated），《（试行）》应新建（created）
                assert (run.created_count, run.updated_count, run.unchanged_count) == (
                    1,
                    1,
                    0,
                )
                docs = list((await session.scalars(select(Document))).all())
                assert len(docs) == 3
                aml_versions = list(
                    (
                        await session.scalars(
                            select(DocumentVersion).where(
                                DocumentVersion.document_id == manual_aml_id
                            )
                        )
                    ).all()
                )
                assert len(aml_versions) == 1
                assert (
                    aml_versions[0].file_name == "中华人民共和国反洗钱法（2024年修订）.pdf"
                )

    asyncio.run(scenario())


def test_deleted_crawl_item_not_recreated_when_content_unchanged():
    async def scenario():
        async with _open_env() as (sessions, storage):
            seed = "https://investor.szse.cn/lawrules/index.html"
            pdf_url = "https://investor.szse.cn/lawrules/P020240912341798038754.pdf"
            html_body = f'<a href="{pdf_url}">公平竞争相关法律法规政策</a>'.encode()

            source_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="深交所法律",
                        adapter="generic",
                        enabled=True,
                        allowed_hosts=["investor.szse.cn"],
                        seeds=[seed],
                        link_pattern=r"\.pdf($|\?)",
                        max_depth=1,
                        max_tasks=10,
                        interval_seconds=0,
                    )
                )

            def make_fetcher():
                return lambda _cfg: _ScriptedFetcher(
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
                )

            run1_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run1_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run1_id, sessions, storage, fetcher_factory=make_fetcher()
            )

            # 模拟管理员删除该制度（crawl_item.document_id 置空，但 last_sha256 保留）
            async with sessions() as session, session.begin():
                item = await session.scalar(select(CrawlItem))
                assert item is not None
                item.document_id = None
                item.latest_version_id = None
                for v in (await session.scalars(select(DocumentVersion))).all():
                    await session.delete(v)
                for d in (await session.scalars(select(Document))).all():
                    await session.delete(d)

            run2_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run2_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run2_id, sessions, storage, fetcher_factory=make_fetcher()
            )

            async with sessions() as session:
                run2 = await session.get(CrawlRun, run2_id)
                assert run2 is not None
                assert (
                    run2.created_count,
                    run2.updated_count,
                    run2.unchanged_count,
                ) == (0, 0, 1)
                assert len(list((await session.scalars(select(Document))).all())) == 0

    asyncio.run(scenario())


def test_nfra_incremental_skips_known_urls_and_advances_to_new_items():
    """NFRA 等不可变 URL 源在增量采集时自动跳过已采 URL，不占用 max_tasks 且不因动态 PDF 重复建版本。"""

    class _NfraFetcher:
        def __init__(self, pdf_payload: bytes) -> None:
            self.pdf_payload = pdf_payload
            self.downloaded_urls: list[str] = []

        def get(self, url: str, *, robots: bool = True) -> FetchResult:
            if "guizhang.html" in url:
                return FetchResult(
                    body=b"<html><body></body></html>",
                    final_url=url,
                    headers={"Content-Type": "text/html; charset=utf-8"},
                    encoding="utf-8",
                )
            self.downloaded_urls.append(url)
            return FetchResult(
                body=self.pdf_payload,
                final_url=url,
                headers={"Content-Type": "application/pdf"},
                encoding="utf-8",
            )

        def post_json(
            self, url: str, payload: dict[str, object], *, robots: bool = True
        ) -> FetchResult:
            body = (
                '{"rptCode": 200, "data": {"total": 2, "lists": ['
                '{"docId": "1001", "itemId": "4214", "docTitle": "规章一办法"},'
                '{"docId": "1002", "itemId": "4214", "docTitle": "规章二办法"}'
                "]}}"
            ).encode("utf-8")
            return FetchResult(
                body=body,
                final_url=url,
                headers={"Content-Type": "application/json; charset=utf-8"},
                encoding="utf-8",
            )

    async def scenario():
        async with _open_env() as (sessions, storage):
            seed = "https://www.nfra.gov.cn/cn/view/pages/zhengwuxinxi/guizhang.html"
            pdf1 = "https://www.nfra.gov.cn/cbircweb/download/downloadguizPdf?docId=1001"
            pdf2 = "https://www.nfra.gov.cn/cbircweb/download/downloadguizPdf?docId=1002"
            source_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="NFRA增量源",
                        adapter="nfra",
                        enabled=True,
                        allowed_hosts=["www.nfra.gov.cn"],
                        seeds=[seed],
                        link_pattern=r"^https://www\.nfra\.gov\.cn/cbircweb/download/downloadguizPdf\?docId=",
                        max_depth=1,
                        max_tasks=2,  # 1 种子 + 1 篇新制度
                        interval_seconds=0,
                    )
                )

            f1 = _NfraFetcher(PDF_V1)
            run1_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run1_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run1_id, sessions, storage, fetcher_factory=lambda _c: f1
            )
            assert f1.downloaded_urls == [pdf1]

            # 第二轮即使 PDF_V2 字节不同（模拟动态 PDF），也不应重下 pdf1，而应跳过并抓取 pdf2
            f2 = _NfraFetcher(PDF_V2)
            run2_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run2_id, source_id=source_id, trigger="manual"))
            await execute_crawl_run(
                run2_id, sessions, storage, fetcher_factory=lambda _c: f2
            )
            assert f2.downloaded_urls == [pdf2]

            async with sessions() as session:
                run2 = await session.get(CrawlRun, run2_id)
                assert run2 is not None
                assert (
                    run2.discovered_count,
                    run2.created_count,
                    run2.updated_count,
                    run2.unchanged_count,
                ) == (2, 1, 0, 1)
                docs = list((await session.scalars(select(Document))).all())
                assert len(docs) == 2

    asyncio.run(scenario())


def test_incremental_skips_already_ingested_library_titles_unless_newer_revision():
    """库内已有版本的同名制度在发现阶段自动跳过且不占配额；有更新修订年份的仍会采集为新版本。"""
    from datetime import date

    async def scenario():
        async with _open_env() as (sessions, storage):
            seed = "https://investor.szse.cn/lawrules/index.html"
            pdf_cap = "https://investor.szse.cn/lawrules/P1.pdf"
            pdf_aml_old = "https://investor.szse.cn/lawrules/P2.pdf"
            pdf_aml_new = "https://investor.szse.cn/lawrules/P3.pdf"
            pdf_brand_new = "https://investor.szse.cn/lawrules/P4.pdf"
            html_body = (
                "<html><body>"
                f'<a href="{pdf_cap}">【证监会公告〔2026〕8号】商业银行资本管理办法</a>'
                f'<a href="{pdf_aml_old}">中华人民共和国反洗钱法（2006年修订）</a>'
                f'<a href="{pdf_aml_new}">中华人民共和国反洗钱法（2024年修订）</a>'
                f'<a href="{pdf_brand_new}">证券经纪业务管理办法</a>'
                "</body></html>"
            ).encode("utf-8")

            cap_id = uuid4()
            aml_id = uuid4()
            source_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(Document(id=cap_id, title="商业银行资本管理办法"))
                session.add(
                    DocumentVersion(
                        document_id=cap_id,
                        status="published",
                        published_date=date(2023, 10, 26),
                        file_name="商业银行资本管理办法.pdf",
                        file_type="pdf",
                        size_bytes=100,
                        sha256="a" * 64,
                        object_key="orig/cap.pdf",
                        parse_options={},
                    )
                )
                session.add(Document(id=aml_id, title="中华人民共和国反洗钱法"))
                session.add(
                    DocumentVersion(
                        document_id=aml_id,
                        status="published",
                        published_date=date(2006, 10, 31),
                        file_name="中华人民共和国反洗钱法.pdf",
                        file_type="pdf",
                        size_bytes=100,
                        sha256="b" * 64,
                        object_key="orig/aml.pdf",
                        parse_options={},
                    )
                )
                session.add(
                    CrawlSource(
                        id=source_id,
                        name="深交所法律",
                        adapter="szse",
                        enabled=True,
                        allowed_hosts=["investor.szse.cn"],
                        seeds=[seed],
                        link_pattern=r"\.pdf($|\?)",
                        max_depth=1,
                        max_tasks=3,  # 1 种子 + 2 篇新文件
                        interval_seconds=0,
                    )
                )

            fetched: list[str] = []

            class _TrackingFetcher(_ScriptedFetcher):
                def get(self, url: str, *, robots: bool = True) -> FetchResult:
                    fetched.append(url)
                    return super().get(url, robots=robots)

            run_id = uuid4()
            async with sessions() as session, session.begin():
                session.add(CrawlRun(id=run_id, source_id=source_id, trigger="manual"))

            await execute_crawl_run(
                run_id,
                sessions,
                storage,
                fetcher_factory=lambda _c: _TrackingFetcher(
                    {
                        seed: FetchResult(
                            body=html_body,
                            final_url=seed,
                            headers={"Content-Type": "text/html; charset=utf-8"},
                            encoding="utf-8",
                        ),
                        pdf_aml_new: FetchResult(
                            body=PDF_V1,
                            final_url=pdf_aml_new,
                            headers={"Content-Type": "application/pdf"},
                            encoding="utf-8",
                        ),
                        pdf_brand_new: FetchResult(
                            body=PDF_V2,
                            final_url=pdf_brand_new,
                            headers={"Content-Type": "application/pdf"},
                            encoding="utf-8",
                        ),
                    }
                ),
            )

            # 已入库的 pdf_cap 与 pdf_aml_old 未被下载，且不占用 max_tasks 配额
            assert fetched == [seed, pdf_aml_new, pdf_brand_new]
            async with sessions() as session:
                run = await session.get(CrawlRun, run_id)
                assert run is not None
                assert (
                    run.discovered_count,
                    run.created_count,
                    run.updated_count,
                    run.unchanged_count,
                ) == (4, 1, 1, 2)

    asyncio.run(scenario())
