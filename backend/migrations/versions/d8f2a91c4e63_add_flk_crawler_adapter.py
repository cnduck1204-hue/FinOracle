"""Add flk adapter to crawl_sources.adapter enum.

Revision ID: d8f2a91c4e63
Revises: c7e1a48f2d90
Create Date: 2026-12-09 11:02:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8f2a91c4e63"
down_revision: str | Sequence[str] | None = "c7e1a48f2d90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "crawl_sources",
        "adapter",
        existing_type=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", "pbc", "safe",
            name="crawl_source_adapter",
        ),
        type_=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", "pbc", "safe", "flk",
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
            "generic", "szse", "nfra", "csrc", "gov_cn", "pbc", "safe", "flk",
            name="crawl_source_adapter",
        ),
        type_=sa.Enum(
            "generic", "szse", "nfra", "csrc", "gov_cn", "pbc", "safe",
            name="crawl_source_adapter",
        ),
        existing_nullable=False,
        existing_server_default="generic",
    )
