"""Create document relations for the knowledge graph.

Revision ID: b3a96d41c8f2
Revises: e7c9b31a4d52
Create Date: 2026-12-01 10:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "b3a96d41c8f2"
down_revision: str | Sequence[str] | None = "e7c9b31a4d52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_relations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_version_id", sa.Uuid(), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=False),
        sa.Column("target_document_id", sa.Uuid(), nullable=True),
        sa.Column("target_title", sa.String(length=512), nullable=False),
        sa.Column("target_key", sa.String(length=255), nullable=False),
        sa.Column("target_number", sa.String(length=128), nullable=True),
        sa.Column(
            "relation_type",
            sa.Enum(
                "cites",
                "based_on",
                "amends",
                "repeals",
                "related",
                name="document_relation_type",
            ),
            nullable=False,
        ),
        sa.Column(
            "method", sa.String(length=16), server_default="rule", nullable=False
        ),
        sa.Column("confidence", sa.SmallInteger(), nullable=False),
        sa.Column("mentions", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("article", sa.String(length=64), nullable=True),
        sa.Column("evidence_chunk_id", sa.BigInteger(), nullable=True),
        sa.Column("excerpt", sa.String(length=600), server_default="", nullable=False),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_version_id", "source_document_id"],
            ["document_versions.id", "document_versions.document_id"],
            name="fk_document_relations_source_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_document_id"],
            ["documents.id"],
            name="fk_document_relations_target",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_version_id",
            "target_key",
            name="uq_document_relations_source_target",
        ),
    )
    op.create_index(
        "ix_document_relations_source_document",
        "document_relations",
        ["source_document_id"],
    )
    op.create_index(
        "ix_document_relations_target_document",
        "document_relations",
        ["target_document_id"],
    )
    op.create_index(
        "ix_document_relations_target_key", "document_relations", ["target_key"]
    )


def downgrade() -> None:
    op.drop_index("ix_document_relations_target_key", table_name="document_relations")
    op.drop_index(
        "ix_document_relations_target_document", table_name="document_relations"
    )
    op.drop_index(
        "ix_document_relations_source_document", table_name="document_relations"
    )
    op.drop_table("document_relations")
