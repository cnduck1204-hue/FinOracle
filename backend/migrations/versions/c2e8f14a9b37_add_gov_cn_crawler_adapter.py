"""Add gov_cn adapter to crawl_sources.adapter enum.

Revision ID: c2e8f14a9b37
Revises: a9c4e72b1f08
Create Date: 2026-12-04 16:22:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c2e8f14a9b37"
down_revision: str | Sequence[str] | None = "a9c4e72b1f08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic", "szse", "nfra", "csrc", name="crawl_source_adapter"
        ),
        type_=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", name="crawl_source_adapter"
        ),
        existing_nullable=False,
        existing_server_default="generic",
    )


def downgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", name="crawl_source_adapter"
        ),
        type_=sa.Enum(
            "generic", "szse", "nfra", "csrc", name="crawl_source_adapter"
        ),
        existing_nullable=False,
        existing_server_default="generic",
    )
