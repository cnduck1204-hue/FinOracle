"""金融制度增量采集：采集源配置、同步运行记录与单条 URL 增量状态。"""

from datetime import datetime
from typing import Literal, get_args
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    true,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utc_now

CrawlAdapter = Literal["generic", "szse", "nfra", "csrc", "gov_cn", "pbc", "safe", "flk"]
CrawlSourceStatus = Literal["idle", "queued", "running", "succeeded", "failed"]
CrawlTrigger = Literal["manual", "scheduled"]
CrawlRunStatus = Literal["queued", "running", "succeeded", "failed"]
CrawlItemStatus = Literal["created", "updated", "unchanged", "failed"]

CRAWL_ADAPTERS: tuple[CrawlAdapter, ...] = get_args(CrawlAdapter)
CRAWL_SOURCE_STATUSES: tuple[CrawlSourceStatus, ...] = get_args(CrawlSourceStatus)
CRAWL_TRIGGERS: tuple[CrawlTrigger, ...] = get_args(CrawlTrigger)
CRAWL_RUN_STATUSES: tuple[CrawlRunStatus, ...] = get_args(CrawlRunStatus)
CRAWL_ITEM_STATUSES: tuple[CrawlItemStatus, ...] = get_args(CrawlItemStatus)
ACTIVE_CRAWL_RUN_STATUSES: tuple[CrawlRunStatus, ...] = ("queued", "running")

DEFAULT_LINK_PATTERN = r"\.pdf($|\?)"
DEFAULT_USER_AGENT = "FinOracleCrawler/1.0"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024

# SQLite 单元测试仅 INTEGER PRIMARY KEY 自增，MySQL 使用 BIGINT
_BIGINT_ID = BigInteger().with_variant(Integer(), "sqlite")


class CrawlSource(Base):
    """监管网站增量采集源配置。"""

    __tablename__ = "crawl_sources"

    __table_args__ = (
        UniqueConstraint("name", name="uq_crawl_sources_name"),
        Index("ix_crawl_sources_enabled_next_run", "enabled", "next_run_at"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    name: Mapped[str] = mapped_column(String(128))
    adapter: Mapped[str] = mapped_column(
        Enum(*CRAWL_ADAPTERS, name="crawl_source_adapter", validate_strings=True),
        default="generic",
        server_default="generic",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )

    allowed_hosts: Mapped[list[str]] = mapped_column(JSON)
    seeds: Mapped[list[str]] = mapped_column(JSON)
    link_pattern: Mapped[str] = mapped_column(
        String(512), default=DEFAULT_LINK_PATTERN, server_default=DEFAULT_LINK_PATTERN
    )
    title_include_pattern: Mapped[str | None] = mapped_column(String(512), default=None)
    title_exclude_pattern: Mapped[str | None] = mapped_column(String(512), default=None)
    max_depth: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    max_tasks: Mapped[int] = mapped_column(Integer, default=100, server_default="100")
    interval_seconds: Mapped[float] = mapped_column(
        Float, default=1.0, server_default="1"
    )
    timeout_seconds: Mapped[int] = mapped_column(
        Integer, default=20, server_default="20"
    )
    max_bytes: Mapped[int] = mapped_column(
        BigInteger, default=DEFAULT_MAX_BYTES, server_default=str(DEFAULT_MAX_BYTES)
    )
    respect_robots: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )
    user_agent: Mapped[str] = mapped_column(
        String(128), default=DEFAULT_USER_AGENT, server_default=DEFAULT_USER_AGENT
    )

    default_issuer: Mapped[str | None] = mapped_column(String(255), default=None)
    default_category: Mapped[str | None] = mapped_column(String(64), default=None)
    default_tags: Mapped[list[str] | None] = mapped_column(JSON, default=None)

    schedule_interval_minutes: Mapped[int | None] = mapped_column(
        Integer, default=None
    )
    next_run_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), default=None)
    last_run_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), default=None)
    last_status: Mapped[str] = mapped_column(
        Enum(*CRAWL_SOURCE_STATUSES, name="crawl_source_status", validate_strings=True),
        default="idle",
        server_default="idle",
    )

    created_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", name="fk_crawl_sources_created_by", ondelete="SET NULL"),
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), default=utc_now, onupdate=utc_now
    )


class CrawlRun(Base):
    """一次增量同步运行记录（兼作 worker 认领队列）。"""

    __tablename__ = "crawl_runs"

    __table_args__ = (
        Index("ix_crawl_runs_source_created", "source_id", "created_at"),
        Index("ix_crawl_runs_status_created", "status", "created_at"),
        Index("ix_crawl_runs_status_lease", "status", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid4
    )
    source_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "crawl_sources.id", name="fk_crawl_runs_source_id", ondelete="CASCADE"
        ),
    )
    trigger: Mapped[str] = mapped_column(
        Enum(*CRAWL_TRIGGERS, name="crawl_run_trigger", validate_strings=True),
        default="manual",
        server_default="manual",
    )
    status: Mapped[str] = mapped_column(
        Enum(*CRAWL_RUN_STATUSES, name="crawl_run_status", validate_strings=True),
        default="queued",
        server_default="queued",
    )

    locked_by: Mapped[str | None] = mapped_column(String(64), default=None)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DATETIME(fsp=6), default=None
    )

    discovered_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    created_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    error_message: Mapped[str | None] = mapped_column(String(1000), default=None)
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", name="fk_crawl_runs_created_by", ondelete="SET NULL"),
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), default=None)


class CrawlItem(Base):
    """单条 URL 的增量状态与系统内制度/版本/解析任务映射。"""

    __tablename__ = "crawl_items"

    __table_args__ = (
        UniqueConstraint("source_id", "url_hash", name="uq_crawl_items_source_url"),
        Index("ix_crawl_items_last_run_id", "last_run_id"),
        Index("ix_crawl_items_document_id", "document_id"),
    )

    id: Mapped[int] = mapped_column(_BIGINT_ID, primary_key=True, autoincrement=True)
    source_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "crawl_sources.id", name="fk_crawl_items_source_id", ondelete="CASCADE"
        ),
    )
    last_run_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "crawl_runs.id", name="fk_crawl_items_last_run_id", ondelete="SET NULL"
        ),
        default=None,
    )

    url_hash: Mapped[str] = mapped_column(String(64))
    download_url: Mapped[str] = mapped_column(String(2048))
    source_page_url: Mapped[str | None] = mapped_column(String(2048), default=None)
    title: Mapped[str | None] = mapped_column(String(255), default=None)

    last_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    last_status: Mapped[str] = mapped_column(
        Enum(*CRAWL_ITEM_STATUSES, name="crawl_item_status", validate_strings=True)
    )
    last_error: Mapped[str | None] = mapped_column(String(1000), default=None)

    document_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "documents.id", name="fk_crawl_items_document_id", ondelete="SET NULL"
        ),
        default=None,
    )
    latest_version_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "document_versions.id",
            name="fk_crawl_items_latest_version_id",
            ondelete="SET NULL",
        ),
        default=None,
    )
    latest_job_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "import_jobs.id", name="fk_crawl_items_latest_job_id", ondelete="SET NULL"
        ),
        default=None,
    )

    first_seen_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), default=utc_now, onupdate=utc_now
    )
