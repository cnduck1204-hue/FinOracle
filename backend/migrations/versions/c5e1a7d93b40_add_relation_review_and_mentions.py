"""Add review status and per-mention details to document relations.

Revision ID: c5e1a7d93b40
Revises: b3a96d41c8f2
Create Date: 2026-12-02 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "c5e1a7d93b40"
down_revision: str | Sequence[str] | None = "b3a96d41c8f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_relations",
        sa.Column(
            "review_status",
            sa.Enum("auto", "confirmed", "rejected", name="document_relation_review"),
            server_default="auto",
            nullable=False,
        ),
    )
    op.add_column(
        "document_relations", sa.Column("reviewed_by", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "document_relations",
        sa.Column("reviewed_at", mysql.DATETIME(fsp=6), nullable=True),
    )
    op.create_foreign_key(
        "fk_document_relations_reviewed_by",
        "document_relations",
        "users",
        ["reviewed_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "document_relation_mentions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("relation_id", sa.BigInteger(), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("chunk_id", sa.BigInteger(), nullable=True),
        sa.Column("relation_type", sa.String(length=16), nullable=False),
        sa.Column("cited_article", sa.String(length=64), nullable=True),
        sa.Column("excerpt", sa.String(length=600), server_default="", nullable=False),
        sa.ForeignKeyConstraint(
            ["relation_id"],
            ["document_relations.id"],
            name="fk_document_relation_mentions_relation",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_document_relation_mentions_relation",
        "document_relation_mentions",
        ["relation_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_document_relation_mentions_relation",
        table_name="document_relation_mentions",
    )
    op.drop_table("document_relation_mentions")
    op.drop_constraint(
        "fk_document_relations_reviewed_by", "document_relations", type_="foreignkey"
    )
    op.drop_column("document_relations", "reviewed_at")
    op.drop_column("document_relations", "reviewed_by")
    op.drop_column("document_relations", "review_status")
