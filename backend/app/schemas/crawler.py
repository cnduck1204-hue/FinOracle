"""增量采集管理端 API 的请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.crawler import (
    DEFAULT_LINK_PATTERN,
    DEFAULT_MAX_BYTES,
    DEFAULT_USER_AGENT,
    CrawlAdapter,
    CrawlItemStatus,
    CrawlRunStatus,
    CrawlSourceStatus,
    CrawlTrigger,
)


class CrawlSourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    adapter: CrawlAdapter = "generic"
    enabled: bool = True
    allowed_hosts: list[str] = Field(min_length=1, max_length=32)
    seeds: list[str] = Field(min_length=1, max_length=50)
    link_pattern: str = Field(default=DEFAULT_LINK_PATTERN, min_length=1, max_length=512)
    title_include_pattern: str | None = Field(default=None, max_length=512)
    title_exclude_pattern: str | None = Field(default=None, max_length=512)
    max_depth: int = Field(default=2, ge=0, le=5)
    max_tasks: int = Field(default=100, ge=1, le=2000)
    interval_seconds: float = Field(default=1.0, ge=0.0, le=60.0)
    timeout_seconds: int = Field(default=20, ge=3, le=120)
    max_bytes: int = Field(default=DEFAULT_MAX_BYTES, ge=1024, le=100 * 1024 * 1024)
    respect_robots: bool = True
    user_agent: str = Field(default=DEFAULT_USER_AGENT, min_length=1, max_length=128)
    default_issuer: str | None = Field(default=None, max_length=255)
    default_category: str | None = Field(default=None, max_length=64)
    default_tags: list[str] | None = Field(default=None, max_length=20)
    schedule_interval_minutes: int | None = Field(default=None, ge=15, le=43200)


class CrawlSourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    adapter: CrawlAdapter | None = None
    enabled: bool | None = None
    allowed_hosts: list[str] | None = Field(default=None, min_length=1, max_length=32)
    seeds: list[str] | None = Field(default=None, min_length=1, max_length=50)
    link_pattern: str | None = Field(default=None, min_length=1, max_length=512)
    title_include_pattern: str | None = Field(default=None, max_length=512)
    title_exclude_pattern: str | None = Field(default=None, max_length=512)
    max_depth: int | None = Field(default=None, ge=0, le=5)
    max_tasks: int | None = Field(default=None, ge=1, le=2000)
    interval_seconds: float | None = Field(default=None, ge=0.0, le=60.0)
    timeout_seconds: int | None = Field(default=None, ge=3, le=120)
    max_bytes: int | None = Field(default=None, ge=1024, le=100 * 1024 * 1024)
    respect_robots: bool | None = None
    user_agent: str | None = Field(default=None, min_length=1, max_length=128)
    default_issuer: str | None = Field(default=None, max_length=255)
    default_category: str | None = Field(default=None, max_length=64)
    default_tags: list[str] | None = Field(default=None, max_length=20)
    schedule_interval_minutes: int | None = Field(default=None, ge=15, le=43200)


class CrawlSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    adapter: CrawlAdapter
    enabled: bool
    allowed_hosts: list[str]
    seeds: list[str]
    link_pattern: str
    title_include_pattern: str | None = None
    title_exclude_pattern: str | None = None
    max_depth: int
    max_tasks: int
    interval_seconds: float
    timeout_seconds: int
    max_bytes: int
    respect_robots: bool
    user_agent: str
    default_issuer: str | None
    default_category: str | None
    default_tags: list[str] | None
    schedule_interval_minutes: int | None
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_status: CrawlSourceStatus
    created_at: datetime
    updated_at: datetime


class CrawlRunResponse(BaseModel):
    id: UUID
    source_id: UUID
    source_name: str
    trigger: CrawlTrigger
    status: CrawlRunStatus
    discovered_count: int
    created_count: int
    updated_count: int
    unchanged_count: int
    failed_count: int
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class CrawlRunPage(BaseModel):
    items: list[CrawlRunResponse]
    total: int
    page: int
    page_size: int


class CrawlItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: UUID
    last_run_id: UUID | None
    download_url: str
    source_page_url: str | None
    title: str | None
    last_sha256: str | None
    last_status: CrawlItemStatus
    last_error: str | None
    document_id: UUID | None
    latest_version_id: UUID | None
    latest_job_id: UUID | None
    first_seen_at: datetime
    last_seen_at: datetime


class CrawlRunDetailResponse(CrawlRunResponse):
    items: list[CrawlItemResponse]
    items_total: int
