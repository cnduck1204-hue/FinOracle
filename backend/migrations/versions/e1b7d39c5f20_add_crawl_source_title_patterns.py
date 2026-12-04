"""Add title_include_pattern and title_exclude_pattern to crawl_sources.

Revision ID: e1b7d39c5f20
Revises: c2e8f14a9b37
Create Date: 2026-12-04 16:35:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1b7d39c5f20"
down_revision: str | Sequence[str] | None = "c2e8f14a9b37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "crawl_sources",
        sa.Column("title_include_pattern", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "crawl_sources",
        sa.Column("title_exclude_pattern", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("crawl_sources", "title_exclude_pattern")
    op.drop_column("crawl_sources", "title_include_pattern")
