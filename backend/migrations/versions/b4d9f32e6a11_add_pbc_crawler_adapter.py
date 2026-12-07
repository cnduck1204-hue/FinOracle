"""Add pbc adapter to crawl_sources.adapter enum.

Revision ID: b4d9f32e6a11
Revises: a9c4e21b8d30
Create Date: 2026-12-07 19:55:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4d9f32e6a11"
down_revision: str | Sequence[str] | None = "a9c4e21b8d30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", name="crawl_source_adapter"
        ),
        type_=sa.Enum(
            "generic",
            "szse",
            "nfra",
            "csrc",
            "gov_cn",
            "pbc",
            name="crawl_source_adapter",
        ),
        existing_nullable=False,
        existing_server_default="generic",
    )


def downgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic",
            "szse",
            "nfra",
            "csrc",
            "gov_cn",
            "pbc",
            name="crawl_source_adapter",
        ),
        type_=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", name="crawl_source_adapter"
        ),
        existing_nullable=False,
        existing_server_default="generic",
    )
