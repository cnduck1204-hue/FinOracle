"""Add csrc adapter to crawl_sources.adapter enum.

Revision ID: a9c4e72b1f08
Revises: f3a9c18d2e41
Create Date: 2026-12-04 16:08:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9c4e72b1f08"
down_revision: str | Sequence[str] | None = "f3a9c18d2e41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum("generic", "szse", "nfra", name="crawl_source_adapter"),
        type_=sa.Enum("generic", "szse", "nfra", "csrc", name="crawl_source_adapter"),
        existing_nullable=False,
        existing_server_default="generic",
    )


def downgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic", "szse", "nfra", "csrc", name="crawl_source_adapter"
        ),
        type_=sa.Enum("generic", "szse", "nfra", name="crawl_source_adapter"),
        existing_nullable=False,
        existing_server_default="generic",
    )
