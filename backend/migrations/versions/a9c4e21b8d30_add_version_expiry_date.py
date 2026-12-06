"""Add optional expiry_date to document_versions for temporal dual-boundary filtering.

Revision ID: a9c4e21b8d30
Revises: e1b7d39c5f20
Create Date: 2026-12-06 13:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9c4e21b8d30"
down_revision: str | Sequence[str] | None = "e1b7d39c5f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column("expiry_date", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("document_versions", "expiry_date")
