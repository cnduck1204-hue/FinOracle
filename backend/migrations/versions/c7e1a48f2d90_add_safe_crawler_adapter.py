"""Add safe adapter to crawl_sources.adapter enum.

Revision ID: c7e1a48f2d90
Revises: b4d9f32e6a11
Create Date: 2026-12-07 20:06:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e1a48f2d90"
down_revision: str | Sequence[str] | None = "b4d9f32e6a11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
            "generic",
            "szse",
            "nfra",
            "csrc",
            "gov_cn",
            "pbc",
            "safe",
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
            "safe",
            name="crawl_source_adapter",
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
