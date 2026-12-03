"""Create crawler tables for incremental financial regulation ingestion.

Revision ID: d4f8a21e7c09
Revises: c5e1a7d93b40
Create Date: 2026-12-03 21:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "d4f8a21e7c09"
down_revision: str | Sequence[str] | None = "c5e1a7d93b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crawl_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column(
            "adapter",
            sa.Enum("generic", "szse", name="crawl_source_adapter"),
            server_default="generic",
            nullable=False,
        ),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.true(), nullable=False
        ),
        sa.Column("allowed_hosts", sa.JSON(), nullable=False),
        sa.Column("seeds", sa.JSON(), nullable=False),
        sa.Column(
            "link_pattern",
            sa.String(length=512),
            server_default=r"\.pdf($|\?)",
            nullable=False,
        ),
        sa.Column("max_depth", sa.Integer(), server_default="2", nullable=False),
        sa.Column("max_tasks", sa.Integer(), server_default="100", nullable=False),
        sa.Column(
            "interval_seconds", sa.Float(), server_default="1", nullable=False
        ),
        sa.Column(
            "timeout_seconds", sa.Integer(), server_default="20", nullable=False
        ),
        sa.Column(
            "max_bytes",
            sa.BigInteger(),
            server_default=str(20 * 1024 * 1024),
            nullable=False,
        ),
        sa.Column(
            "respect_robots",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column(
            "user_agent",
            sa.String(length=128),
            server_default="FinOracleCrawler/1.0",
            nullable=False,
        ),
        sa.Column("default_issuer", sa.String(length=255), nullable=True),
        sa.Column("default_category", sa.String(length=64), nullable=True),
        sa.Column("default_tags", sa.JSON(), nullable=True),
        sa.Column("schedule_interval_minutes", sa.Integer(), nullable=True),
        sa.Column("next_run_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("last_run_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column(
            "last_status",
            sa.Enum(
                "idle",
                "queued",
                "running",
                "succeeded",
                "failed",
                name="crawl_source_status",
            ),
            server_default="idle",
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_crawl_sources_created_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_crawl_sources_name"),
    )
    op.create_index(
        "ix_crawl_sources_enabled_next_run",
        "crawl_sources",
        ["enabled", "next_run_at"],
    )

    op.create_table(
        "crawl_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column(
            "trigger",
            sa.Enum("manual", "scheduled", name="crawl_run_trigger"),
            server_default="manual",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum("queued", "running", "succeeded", "failed", name="crawl_run_status"),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("locked_by", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column(
            "discovered_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("created_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("updated_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "unchanged_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.String(length=1000), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("started_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("finished_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["crawl_sources.id"],
            name="fk_crawl_runs_source_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_crawl_runs_created_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_crawl_runs_source_created",
        "crawl_runs",
        ["source_id", "created_at"],
    )
    op.create_index(
        "ix_crawl_runs_status_created",
        "crawl_runs",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_crawl_runs_status_lease",
        "crawl_runs",
        ["status", "lease_expires_at"],
    )

    op.create_table(
        "crawl_items",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("last_run_id", sa.Uuid(), nullable=True),
        sa.Column("url_hash", sa.String(length=64), nullable=False),
        sa.Column("download_url", sa.String(length=2048), nullable=False),
        sa.Column("source_page_url", sa.String(length=2048), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("last_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "last_status",
            sa.Enum(
                "created",
                "updated",
                "unchanged",
                "failed",
                name="crawl_item_status",
            ),
            nullable=False,
        ),
        sa.Column("last_error", sa.String(length=1000), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("latest_version_id", sa.Uuid(), nullable=True),
        sa.Column("latest_job_id", sa.Uuid(), nullable=True),
        sa.Column("first_seen_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("last_seen_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["crawl_sources.id"],
            name="fk_crawl_items_source_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["crawl_runs.id"],
            name="fk_crawl_items_last_run_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_crawl_items_document_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["latest_version_id"],
            ["document_versions.id"],
            name="fk_crawl_items_latest_version_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["latest_job_id"],
            ["import_jobs.id"],
            name="fk_crawl_items_latest_job_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "url_hash", name="uq_crawl_items_source_url"),
    )
    op.create_index("ix_crawl_items_last_run_id", "crawl_items", ["last_run_id"])
    op.create_index("ix_crawl_items_document_id", "crawl_items", ["document_id"])


def downgrade() -> None:
    op.drop_index("ix_crawl_items_document_id", table_name="crawl_items")
    op.drop_index("ix_crawl_items_last_run_id", table_name="crawl_items")
    op.drop_table("crawl_items")

    op.drop_index("ix_crawl_runs_status_lease", table_name="crawl_runs")
    op.drop_index("ix_crawl_runs_status_created", table_name="crawl_runs")
    op.drop_index("ix_crawl_runs_source_created", table_name="crawl_runs")
    op.drop_table("crawl_runs")

    op.drop_index("ix_crawl_sources_enabled_next_run", table_name="crawl_sources")
    op.drop_table("crawl_sources")
