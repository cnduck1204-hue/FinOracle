"""Add indexes on documents.title and document_chunks.article for exact locators.

Revision ID: f9a4c2d1e8b3
Revises: d8f2a91c4e63
Create Date: 2026-12-23 14:35:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "f9a4c2d1e8b3"
down_revision: str | Sequence[str] | None = "d8f2a91c4e63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_documents_title", "documents", ["title"])
    op.create_index("ix_document_chunks_article", "document_chunks", ["article"])


def downgrade() -> None:
    op.drop_index("ix_document_chunks_article", table_name="document_chunks")
    op.drop_index("ix_documents_title", table_name="documents")
