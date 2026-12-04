"""Add nfra adapter to crawl_sources.adapter enum.

Revision ID: f3a9c18d2e41
Revises: d4f8a21e7c09
Create Date: 2026-12-04 15:50:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3a9c18d2e41"
down_revision: str | Sequence[str] | None = "d4f8a21e7c09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum("generic", "szse", name="crawl_source_adapter"),
        type_=sa.Enum("generic", "szse", "nfra", name="crawl_source_adapter"),
        existing_nullable=False,
        existing_server_default="generic",
    )


def downgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum("generic", "szse", "nfra", name="crawl_source_adapter"),
        type_=sa.Enum("generic", "szse", name="crawl_source_adapter"),
        existing_nullable=False,
        existing_server_default="generic",
    )
