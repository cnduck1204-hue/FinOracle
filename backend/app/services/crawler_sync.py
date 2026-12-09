"""增量同步执行服务：抓取 PDF 原件、对比 SHA-256、写入草稿版本并触发解析/图谱流水线。"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.concurrency import run_sync_to_completion
from app.crawler import (
    CrawlConfig,
    CrawledDocument,
    CrawlFailure,
    CrawlOutcome,
    FetcherProtocol,
    crawl_source,
    normalize_url,
    url_digest,
)
from app.db.base import utc_now
from app.graph.normalize import canonical_key, is_generic
from app.models.crawler import CrawlItem, CrawlSource
from app.models.document import Document, DocumentVersion
from app.models.import_job import ImportJob
from app.rag.parsing.parameters import ParseOptionsInput
from app.repositories.crawler import (
    CrawlItemRepository,
    CrawlRunRepository,
    CrawlSourceRepository,
)
from app.repositories.documents import DocumentRepository, DocumentVersionRepository
from app.repositories.import_jobs import ImportJobRepository
from app.services.document_imports import clean_file_name
from app.storage import ObjectStorage
from app.storage.keys import original_key

logger = logging.getLogger(__name__)

FetcherFactory = Callable[[CrawlConfig], FetcherProtocol]
Clock = Callable[[], datetime]
_ERROR_LIMIT = 1000
_TITLE_LIMIT = 255
_FILE_STEM_LIMIT = 180
# 剥离开头的方括号公告/文号前缀，例如“【证监会公告〔2026〕8号】上市公司董事会秘书监管规则”
_LEADING_BRACKET_PREFIX = re.compile(r"^\s*[【\[][^】\]]{1,40}[】\]]\s*")
# 仅剥离末尾的年份/修订版次括注，保留“（试行）”等区分不同制度的标记
_REVISION_SUFFIX = re.compile(
    r"\s*[（(]\s*(?P<year>\d{4})\s*年?(?:第[一二三四五六七八九十\d]+次)?(?:修订|修正|颁布|发布|通过|施行|版)\s*[）)]\s*$"
)
_YEAR_IN_TEXT = re.compile(r"(19\d{2}|20\d{2})")
# 这些官方站点的每份发文都对应独立不可变 URL（docId / 时间戳文件名 / content_id）；
# 修订后会发布新 URL，而部分站点（如 NFRA）每次下载会动态生成 PDF 导致 SHA-256 漂移。
_IMMUTABLE_URL_ADAPTERS = frozenset({"nfra", "csrc", "szse", "gov_cn", "pbc", "safe", "flk"})


def _dedup_title_key(title: str) -> str:
    stripped = _LEADING_BRACKET_PREFIX.sub("", title.strip())
    stripped = _REVISION_SUFFIX.sub("", stripped)
    return canonical_key(stripped)


def _extract_revision_year(title: str | None) -> int | None:
    if not title:
        return None
    text = title.strip()
    if text.lower().endswith((".pdf", ".md", ".docx", ".doc")):
        text = text.rsplit(".", 1)[0]
    match = _REVISION_SUFFIX.search(text)
    if match is None:
        return None
    return int(match.group("year"))


def _build_ingested_title_index(
    rows: list[tuple[UUID, str, str | None, str | None, date | None, date | None]],
) -> dict[str, int]:
    """构建 {规范化制度名: 库内已知最大年份(无年份则为 0)}，供增量跳过已入库制度。"""
    index: dict[str, int] = {}
    for _doc_id, title, file_name, doc_number, pub_date, eff_date in rows:
        key = _dedup_title_key(title)
        if not key or is_generic(key):
            continue
        years: list[int] = []
        for candidate in (title, file_name):
            y = _extract_revision_year(candidate)
            if y is not None:
                years.append(y)
        if doc_number:
            for m in _YEAR_IN_TEXT.finditer(doc_number):
                years.append(int(m.group(1)))
        if pub_date is not None:
            years.append(pub_date.year)
        if eff_date is not None:
            years.append(eff_date.year)
        max_year = max(years, default=0)
        if key not in index or max_year > index[key]:
            index[key] = max_year
    return index


def _is_title_already_ingested(
    title: str | None, ingested_max_year: dict[str, int]
) -> bool:
    if not title or not title.strip():
        return False
    key = _dedup_title_key(title)
    if not key or is_generic(key) or key not in ingested_max_year:
        return False
    rev_year = _extract_revision_year(title)
    if rev_year is None:
        return True
    return ingested_max_year[key] >= rev_year


def _config_from_source(source: CrawlSource) -> CrawlConfig:
    return CrawlConfig(
        adapter=source.adapter,
        allowed_hosts=tuple(source.allowed_hosts or ()),
        seeds=tuple(source.seeds or ()),
        link_pattern=source.link_pattern,
        title_include_pattern=source.title_include_pattern,
        title_exclude_pattern=source.title_exclude_pattern,
        max_depth=source.max_depth,
        max_tasks=source.max_tasks,
        interval_seconds=source.interval_seconds,
        timeout_seconds=source.timeout_seconds,
        max_bytes=source.max_bytes,
        respect_robots=source.respect_robots,
        user_agent=source.user_agent,
    )


def _derive_file_name(
    download_url: str,
    title: str | None,
    *,
    file_type: str = "pdf",
) -> str:
    """优先使用清理后的制度标题作为可读文件名，避免站点随机编号（如 P02026...pdf）。"""
    ext = (file_type or "pdf").lower().lstrip(".")
    suffix = f".{ext}"
    cleaned_title = (title or "").strip()
    if cleaned_title:
        base = cleaned_title[:_FILE_STEM_LIMIT]
        if not base.lower().endswith(suffix):
            base = f"{base}{suffix}"
        return clean_file_name(base)
    path_name = unquote(urlsplit(download_url).path.rsplit("/", 1)[-1]).strip()
    if path_name.lower().endswith(suffix):
        return clean_file_name(path_name)
    return clean_file_name(f"regulation{suffix}")


def _derive_title(download_url: str, title: str | None) -> str:
    if title and title.strip():
        return title.strip()[:_TITLE_LIMIT]
    path_name = unquote(urlsplit(download_url).path.rsplit("/", 1)[-1]).strip()
    stem = Path(path_name).stem if path_name else "未命名金融制度"
    return (stem or "未命名金融制度")[:_TITLE_LIMIT]


def _upload_document(
    storage: ObjectStorage,
    key: str,
    content: bytes,
    *,
    file_type: str = "pdf",
) -> None:
    ext = (file_type or "pdf").lower().lstrip(".")
    content_type = (
        "text/markdown; charset=utf-8" if ext == "md" else "application/pdf"
    )
    with tempfile.TemporaryDirectory(prefix="finoracle-crawl-") as workdir:
        path = Path(workdir) / f"document.{ext}"
        path.write_bytes(content)
        storage.put_file(key, path, content_type=content_type)


def _delete_quietly(storage: ObjectStorage, key: str) -> None:
    try:
        storage.delete(key)
    except Exception:
        logger.warning("crawl_cleanup_failed key=%s", key, exc_info=True)


def _safe_url_hash(url: str) -> str:
    try:
        return url_digest(url)
    except ValueError:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()


async def execute_crawl_run(
    run_id: UUID,
    sessions: async_sessionmaker[AsyncSession],
    storage: ObjectStorage,
    *,
    fetcher_factory: FetcherFactory | None = None,
    clock: Clock = utc_now,
) -> None:
    """执行一次已认领（或排队）的增量同步运行。"""
    async with sessions() as session:
        run = await CrawlRunRepository(session).get(run_id)
        if run is None:
            return
        source = await CrawlSourceRepository(session).get(run.source_id)
        if source is None:
            return
        config = _config_from_source(source)
        source_id = source.id
        source_adapter = source.adapter
        source_issuer = source.default_issuer
        source_category = source.default_category
        source_tags = list(source.default_tags) if source.default_tags else None
        created_by = run.created_by
        raw_known_urls = await CrawlItemRepository(session).list_known_urls(source_id)
        ingested_rows = await DocumentRepository(session).list_ingested_title_metadata()

    own_known_urls: set[str] = set()
    for url in raw_known_urls:
        try:
            own_known_urls.add(normalize_url(url))
        except ValueError:
            own_known_urls.add(url)
    ingested_max_year = _build_ingested_title_index(ingested_rows)
    is_immutable_adapter = source_adapter in _IMMUTABLE_URL_ADAPTERS

    def _should_skip(url: str, title: str | None) -> bool:
        if is_immutable_adapter:
            if url in own_known_urls:
                return True
            return _is_title_already_ingested(title, ingested_max_year)
        # generic 适配器：同源同 URL 保留原地更新检测，仅跨来源已入库同名制度自动跳过
        if url in own_known_urls:
            return False
        return _is_title_already_ingested(title, ingested_max_year)

    try:
        fetcher = fetcher_factory(config) if fetcher_factory else None
        outcome: CrawlOutcome = await run_sync_to_completion(
            crawl_source, config, fetcher=fetcher, should_skip=_should_skip
        )

        counts = {
            "created": 0,
            "updated": 0,
            "unchanged": outcome.skipped_existing,
            "failed": 0,
        }

        for doc in outcome.documents:
            status = await _sync_single_document(
                sessions=sessions,
                storage=storage,
                source_id=source_id,
                run_id=run_id,
                doc=doc,
                default_issuer=source_issuer,
                default_category=source_category,
                default_tags=source_tags,
                created_by=created_by,
                ingested_max_year=ingested_max_year,
                clock=clock,
            )
            counts[status if status in counts else "failed"] += 1

        for failure in outcome.failures:
            await _record_failure(
                sessions=sessions,
                source_id=source_id,
                run_id=run_id,
                failure=failure,
                clock=clock,
            )
            counts["failed"] += 1

        await _finalize_run(
            sessions=sessions,
            run_id=run_id,
            source_id=source_id,
            status="succeeded",
            finished_at=clock(),
            discovered_count=len(outcome.documents)
            + len(outcome.failures)
            + outcome.skipped_existing,
            counts=counts,
        )
    except Exception as exc:
        logger.exception("crawl_run_failed run_id=%s", run_id)
        await _finalize_run(
            sessions=sessions,
            run_id=run_id,
            source_id=source_id,
            status="failed",
            finished_at=clock(),
            error_message=str(exc)[:_ERROR_LIMIT],
        )


async def _finalize_run(
    *,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    source_id: UUID,
    status: str,
    finished_at: datetime,
    discovered_count: int | None = None,
    counts: dict[str, int] | None = None,
    error_message: str | None = None,
) -> None:
    async with sessions() as session, session.begin():
        run = await CrawlRunRepository(session).get(run_id, for_update=True)
        if run is not None:
            run.status = status
            if discovered_count is not None:
                run.discovered_count = discovered_count
            if counts is not None:
                run.created_count = counts["created"]
                run.updated_count = counts["updated"]
                run.unchanged_count = counts["unchanged"]
                run.failed_count = counts["failed"]
            run.error_message = error_message
            run.locked_by = None
            run.lease_expires_at = None
            run.finished_at = finished_at

        source = await CrawlSourceRepository(session).get(source_id, for_update=True)
        if source is not None:
            source.last_status = status
            source.last_run_at = finished_at


async def _sync_single_document(
    *,
    sessions: async_sessionmaker[AsyncSession],
    storage: ObjectStorage,
    source_id: UUID,
    run_id: UUID,
    doc: CrawledDocument,
    default_issuer: str | None,
    default_category: str | None,
    default_tags: list[str] | None,
    created_by: UUID | None,
    ingested_max_year: dict[str, int] | None = None,
    clock: Clock,
) -> str:
    url_hash = url_digest(doc.download_url)
    file_type = (doc.file_type or "pdf").lower().lstrip(".")
    title = _derive_title(doc.download_url, doc.title)
    file_name = _derive_file_name(doc.download_url, doc.title, file_type=file_type)
    now = clock()

    # 1. 先检查是否已记录且未变更（含已被管理员删除的同内容条目，以及跨来源规范化同名制度）
    existing_doc_id: UUID | None = None
    async with sessions() as session, session.begin():
        items = CrawlItemRepository(session)
        docs_repo = DocumentRepository(session)
        versions_repo = DocumentVersionRepository(session)
        item = await items.get_by_source_url(source_id, url_hash)
        if item is not None and item.document_id is not None:
            existing_doc = await docs_repo.get(item.document_id)
            if existing_doc is not None:
                existing_doc_id = existing_doc.id
                if item.last_sha256 == doc.sha256:
                    item.last_run_id = run_id
                    item.last_status = "unchanged"
                    item.last_error = None
                    item.source_page_url = doc.source_page_url
                    item.title = title
                    item.last_seen_at = now
                    return "unchanged"
                existing_ver = await versions_repo.get_by_sha256(
                    existing_doc.id, doc.sha256
                )
                if existing_ver is not None:
                    item.last_run_id = run_id
                    item.last_sha256 = doc.sha256
                    item.last_status = "unchanged"
                    item.last_error = None
                    item.latest_version_id = existing_ver.id
                    item.last_seen_at = now
                    return "unchanged"
        elif item is not None and item.document_id is None and item.last_sha256 == doc.sha256:
            # 管理员已手动删除该采集文档且远端文件未变更，避免定时任务反复重新入库
            item.last_run_id = run_id
            item.last_status = "unchanged"
            item.last_error = None
            item.source_page_url = doc.source_page_url
            item.title = title
            item.last_seen_at = now
            return "unchanged"

        # 跨来源规范化标题查重：若库内已有同名制度（如手工导入的《反洗钱法》），
        # 挂到已有制度下作为新草稿版本或直接标记未变更，不再创建重复 Document。
        if existing_doc_id is None:
            key = _dedup_title_key(title)
            if key and not is_generic(key):
                for candidate_id, candidate_title in await docs_repo.list_id_titles():
                    if _dedup_title_key(candidate_title) == key:
                        existing_doc_id = candidate_id
                        existing_ver = await versions_repo.get_by_sha256(
                            candidate_id, doc.sha256
                        )
                        if existing_ver is not None or (
                            ingested_max_year is not None
                            and _is_title_already_ingested(title, ingested_max_year)
                        ):
                            is_new = item is None
                            if item is None:
                                item = CrawlItem(
                                    source_id=source_id,
                                    url_hash=url_hash,
                                    download_url=doc.download_url,
                                    first_seen_at=now,
                                )
                            item.last_run_id = run_id
                            item.download_url = doc.download_url
                            item.source_page_url = doc.source_page_url
                            item.title = title
                            item.last_sha256 = doc.sha256
                            item.last_status = "unchanged"
                            item.last_error = None
                            item.document_id = candidate_id
                            if existing_ver is not None:
                                item.latest_version_id = existing_ver.id
                            item.last_seen_at = now
                            if is_new:
                                await items.add(item)
                            return "unchanged"
                        break

    # 2. 上传新/变更的原件文件到对象存储
    document_id = existing_doc_id or uuid4()
    version_id = uuid4()
    key = original_key(document_id, version_id, file_type)
    uploaded = False
    try:
        await run_sync_to_completion(
            _upload_document, storage, key, doc.content_bytes, file_type=file_type
        )
        uploaded = True

        async with sessions() as session, session.begin():
            docs_repo = DocumentRepository(session)
            versions_repo = DocumentVersionRepository(session)
            jobs_repo = ImportJobRepository(session)
            items_repo = CrawlItemRepository(session)

            if existing_doc_id is not None:
                document = await docs_repo.get(existing_doc_id, for_update=True)
                if document is None:
                    # 并发期间原制度被删除，转为新建
                    existing_doc_id = None
                else:
                    document.updated_at = now

            if existing_doc_id is None:
                external_id = f"crawl:{source_id.hex[:8]}:{url_hash[:16]}"
                document = Document(
                    id=document_id,
                    external_id=external_id,
                    title=title,
                    issuer=default_issuer,
                    category=default_category,
                    tags=default_tags,
                    created_by=created_by,
                )
                await docs_repo.add(document)
                action = "created"
            else:
                action = "updated"

            version = DocumentVersion(
                id=version_id,
                document_id=document_id,
                file_name=file_name,
                file_type=file_type,
                size_bytes=len(doc.content_bytes),
                sha256=doc.sha256,
                object_key=key,
                parse_options=ParseOptionsInput().stored(),
                source_url=doc.source_page_url,
                download_url=doc.download_url,
                validity_status="unknown",
                created_by=created_by,
            )
            await versions_repo.add(version)

            job = ImportJob(
                version_id=version_id,
                kind="parse",
                run_after=now,
                created_by=created_by,
            )
            await jobs_repo.add(job)

            item = await items_repo.get_by_source_url(source_id, url_hash)
            is_new = item is None
            if item is None:
                item = CrawlItem(
                    source_id=source_id,
                    url_hash=url_hash,
                    first_seen_at=now,
                )
            item.last_run_id = run_id
            item.download_url = doc.download_url
            item.source_page_url = doc.source_page_url
            item.title = title
            item.last_sha256 = doc.sha256
            item.last_status = action
            item.last_error = None
            item.document_id = document_id
            item.latest_version_id = version_id
            item.latest_job_id = job.id
            item.last_seen_at = now
            if is_new:
                await items_repo.add(item)
            return action
    except Exception as exc:
        if uploaded:
            await run_sync_to_completion(_delete_quietly, storage, key)
        logger.warning(
            "crawl_item_sync_failed url=%s error=%s", doc.download_url, exc
        )
        await _record_failure(
            sessions=sessions,
            source_id=source_id,
            run_id=run_id,
            failure=CrawlFailure(
                url=doc.download_url,
                source_page_url=doc.source_page_url,
                title=title,
                error=str(exc)[:_ERROR_LIMIT],
            ),
            clock=clock,
        )
        return "failed"


async def _record_failure(
    *,
    sessions: async_sessionmaker[AsyncSession],
    source_id: UUID,
    run_id: UUID,
    failure: CrawlFailure,
    clock: Clock,
) -> None:
    now = clock()
    try:
        normalized = normalize_url(failure.url)
    except ValueError:
        normalized = failure.url[:2048]
    url_hash = _safe_url_hash(failure.url)

    async with sessions() as session, session.begin():
        items_repo = CrawlItemRepository(session)
        item = await items_repo.get_by_source_url(source_id, url_hash)
        is_new = item is None
        if item is None:
            item = CrawlItem(
                source_id=source_id,
                url_hash=url_hash,
                download_url=normalized[:2048],
                source_page_url=failure.source_page_url[:2048]
                if failure.source_page_url
                else None,
                title=failure.title[:_TITLE_LIMIT] if failure.title else None,
                first_seen_at=now,
            )
        item.last_run_id = run_id
        item.last_status = "failed"
        item.last_error = failure.error[:_ERROR_LIMIT]
        item.last_seen_at = now
        if is_new:
            await items_repo.add(item)
