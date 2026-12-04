"""增量采集管理端业务服务：数据源配置 CRUD、手动触发与运行记录查询。"""

from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.crawler.fetch import normalize_url
from app.db.base import utc_now
from app.models.crawler import CrawlRun, CrawlSource
from app.models.user import User
from app.repositories.crawler import (
    CrawlItemRepository,
    CrawlRunRepository,
    CrawlSourceRepository,
)
from app.schemas.crawler import (
    CrawlItemResponse,
    CrawlRunDetailResponse,
    CrawlRunPage,
    CrawlRunResponse,
    CrawlSourceCreate,
    CrawlSourceResponse,
    CrawlSourceUpdate,
)


def _source_not_found() -> AppException:
    return AppException(
        status_code=404, code="CRAWL_SOURCE_NOT_FOUND", message="采集源不存在"
    )


def _run_not_found() -> AppException:
    return AppException(
        status_code=404, code="CRAWL_RUN_NOT_FOUND", message="同步记录不存在"
    )


def _source_name_conflict() -> AppException:
    return AppException(
        status_code=409, code="CRAWL_SOURCE_EXISTS", message="同名采集源已存在"
    )


def _crawl_in_progress() -> AppException:
    return AppException(
        status_code=409,
        code="CRAWL_IN_PROGRESS",
        message="该采集源已有同步任务正在排队或执行中",
    )


def _invalid_config(message: str) -> AppException:
    return AppException(
        status_code=422, code="INVALID_CRAWL_CONFIG", message=message
    )


def _clean_hosts(hosts: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in hosts:
        host = raw.strip().lower()
        if not host:
            continue
        if "://" in host or "/" in host or any(ch.isspace() for ch in host):
            raise _invalid_config(f"允许域名格式无效（只需填写主机名）: {raw}")
        if host not in seen:
            seen.add(host)
            cleaned.append(host)
    if not cleaned:
        raise _invalid_config("至少需要配置一个允许域名")
    return cleaned


def _clean_seeds(seeds: list[str], allowed_hosts: list[str]) -> list[str]:
    allowed = set(allowed_hosts)
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in seeds:
        try:
            normalized = normalize_url(raw)
        except ValueError as exc:
            raise _invalid_config(str(exc)) from exc
        host = (urlsplit(normalized).hostname or "").lower()
        if host not in allowed:
            raise _invalid_config(f"种子地址主机不在允许域名列表中: {raw}")
        if normalized not in seen:
            seen.add(normalized)
            cleaned.append(normalized)
    if not cleaned:
        raise _invalid_config("至少需要配置一个种子地址")
    return cleaned


def _validate_link_pattern(pattern: str) -> str:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise _invalid_config(f"链接正则表达式无效: {exc}") from exc
    return pattern


def _validate_optional_pattern(value: str | None, label: str) -> str | None:
    cleaned = _clean_optional_text(value)
    if cleaned is None:
        return None
    try:
        re.compile(cleaned)
    except re.error as exc:
        raise _invalid_config(f"{label}正则表达式无效: {exc}") from exc
    return cleaned


def _clean_tags(tags: list[str] | None) -> list[str] | None:
    if tags is None:
        return None
    cleaned = [t.strip() for t in tags if t and t.strip()]
    return cleaned or None


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


_DIRECT_UPDATE_FIELDS = (
    "adapter",
    "enabled",
    "max_depth",
    "max_tasks",
    "interval_seconds",
    "timeout_seconds",
    "max_bytes",
    "respect_robots",
)


def _run_response(run: CrawlRun, source_name: str) -> CrawlRunResponse:
    return CrawlRunResponse(
        id=run.id,
        source_id=run.source_id,
        source_name=source_name,
        trigger=run.trigger,  # type: ignore[arg-type]
        status=run.status,  # type: ignore[arg-type]
        discovered_count=run.discovered_count,
        created_count=run.created_count,
        updated_count=run.updated_count,
        unchanged_count=run.unchanged_count,
        failed_count=run.failed_count,
        error_message=run.error_message,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


async def list_sources(session: AsyncSession) -> list[CrawlSourceResponse]:
    sources = await CrawlSourceRepository(session).list_all()
    return [CrawlSourceResponse.model_validate(s) for s in sources]


async def create_source(
    payload: CrawlSourceCreate, user: User, session: AsyncSession
) -> CrawlSourceResponse:
    hosts = _clean_hosts(payload.allowed_hosts)
    seeds = _clean_seeds(payload.seeds, hosts)
    pattern = _validate_link_pattern(payload.link_pattern)
    title_include = _validate_optional_pattern(
        payload.title_include_pattern, "标题白名单"
    )
    title_exclude = _validate_optional_pattern(
        payload.title_exclude_pattern, "标题黑名单"
    )
    now = utc_now()
    next_run_at = (
        now + timedelta(minutes=payload.schedule_interval_minutes)
        if payload.enabled and payload.schedule_interval_minutes is not None
        else None
    )

    async with session.begin():
        repo = CrawlSourceRepository(session)
        if await repo.get_by_name(payload.name.strip()) is not None:
            raise _source_name_conflict()
        source = CrawlSource(
            name=payload.name.strip(),
            adapter=payload.adapter,
            enabled=payload.enabled,
            allowed_hosts=hosts,
            seeds=seeds,
            link_pattern=pattern,
            title_include_pattern=title_include,
            title_exclude_pattern=title_exclude,
            max_depth=payload.max_depth,
            max_tasks=payload.max_tasks,
            interval_seconds=payload.interval_seconds,
            timeout_seconds=payload.timeout_seconds,
            max_bytes=payload.max_bytes,
            respect_robots=payload.respect_robots,
            user_agent=payload.user_agent.strip(),
            default_issuer=_clean_optional_text(payload.default_issuer),
            default_category=_clean_optional_text(payload.default_category),
            default_tags=_clean_tags(payload.default_tags),
            schedule_interval_minutes=payload.schedule_interval_minutes,
            next_run_at=next_run_at,
            created_by=user.id,
        )
        await repo.add(source)
        return CrawlSourceResponse.model_validate(source)


async def update_source(
    source_id: UUID, payload: CrawlSourceUpdate, session: AsyncSession
) -> CrawlSourceResponse:
    fields = payload.model_fields_set
    async with session.begin():
        repo = CrawlSourceRepository(session)
        source = await repo.get(source_id, for_update=True)
        if source is None:
            raise _source_not_found()

        if "name" in fields and payload.name is not None:
            new_name = payload.name.strip()
            if new_name != source.name:
                existing = await repo.get_by_name(new_name)
                if existing is not None and existing.id != source.id:
                    raise _source_name_conflict()
                source.name = new_name

        hosts = (
            _clean_hosts(payload.allowed_hosts)
            if "allowed_hosts" in fields and payload.allowed_hosts is not None
            else list(source.allowed_hosts)
        )
        seeds = (
            _clean_seeds(payload.seeds, hosts)
            if "seeds" in fields and payload.seeds is not None
            else _clean_seeds(list(source.seeds), hosts)
        )
        source.allowed_hosts = hosts
        source.seeds = seeds

        for field_name in _DIRECT_UPDATE_FIELDS:
            if field_name in fields:
                value = getattr(payload, field_name)
                if value is not None:
                    setattr(source, field_name, value)
        if "link_pattern" in fields and payload.link_pattern is not None:
            source.link_pattern = _validate_link_pattern(payload.link_pattern)
        if "title_include_pattern" in fields:
            source.title_include_pattern = _validate_optional_pattern(
                payload.title_include_pattern, "标题白名单"
            )
        if "title_exclude_pattern" in fields:
            source.title_exclude_pattern = _validate_optional_pattern(
                payload.title_exclude_pattern, "标题黑名单"
            )
        if "user_agent" in fields and payload.user_agent is not None:
            source.user_agent = payload.user_agent.strip()
        if "default_issuer" in fields:
            source.default_issuer = _clean_optional_text(payload.default_issuer)
        if "default_category" in fields:
            source.default_category = _clean_optional_text(payload.default_category)
        if "default_tags" in fields:
            source.default_tags = _clean_tags(payload.default_tags)
        if "schedule_interval_minutes" in fields:
            source.schedule_interval_minutes = payload.schedule_interval_minutes

        # 重新计算下一次定时时间
        if not source.enabled or source.schedule_interval_minutes is None:
            source.next_run_at = None
        elif "enabled" in fields or "schedule_interval_minutes" in fields:
            source.next_run_at = utc_now() + timedelta(
                minutes=source.schedule_interval_minutes
            )

        await session.flush()
        return CrawlSourceResponse.model_validate(source)


async def delete_source(source_id: UUID, session: AsyncSession) -> None:
    async with session.begin():
        repo = CrawlSourceRepository(session)
        source = await repo.get(source_id, for_update=True)
        if source is None:
            raise _source_not_found()
        if await CrawlRunRepository(session).get_active_for_source(source_id) is not None:
            raise _crawl_in_progress()
        await repo.delete(source)


async def trigger_source_run(
    source_id: UUID, user: User, session: AsyncSession
) -> CrawlRunResponse:
    async with session.begin():
        source = await CrawlSourceRepository(session).get(source_id, for_update=True)
        if source is None:
            raise _source_not_found()
        runs = CrawlRunRepository(session)
        if await runs.get_active_for_source(source_id) is not None:
            raise _crawl_in_progress()
        run = CrawlRun(
            source_id=source.id,
            trigger="manual",
            status="queued",
            created_by=user.id,
        )
        await runs.add(run)
        source.last_status = "queued"
        return _run_response(run, source.name)


async def list_runs(
    *,
    source_id: UUID | None,
    status: str | None,
    page: int,
    page_size: int,
    session: AsyncSession,
) -> CrawlRunPage:
    offset = (page - 1) * page_size
    rows, total = await CrawlRunRepository(session).list_page(
        source_id=source_id, status=status, offset=offset, limit=page_size
    )
    return CrawlRunPage(
        items=[_run_response(run, source_name) for run, source_name in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def get_run_detail(
    run_id: UUID, session: AsyncSession, *, items_limit: int = 200
) -> CrawlRunDetailResponse:
    row = await CrawlRunRepository(session).get_with_source(run_id)
    if row is None:
        raise _run_not_found()
    run, source_name = row
    items, items_total = await CrawlItemRepository(session).list_for_run(
        run_id, limit=items_limit
    )
    base = _run_response(run, source_name)
    return CrawlRunDetailResponse(
        **base.model_dump(),
        items=[CrawlItemResponse.model_validate(item) for item in items],
        items_total=items_total,
    )
