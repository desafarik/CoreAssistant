"""Stage 3: memory v2 (items, sources, history), pgvector, russian full-text index.

Revision ID: 0004_memory
Revises: 0003_approvals_audit_mcp
Create Date: 2026-12-02
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from coreassistant.db.models import Embedding

revision: str = "0004_memory"
down_revision: str | None = "0003_approvals_audit_mcp"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
SeqType = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    with op.batch_alter_table("chats") as batch:
        batch.add_column(sa.Column("memory_upto", TS))
    op.create_table(
        "memory_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("attributes", JSONType, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("epistemic", sa.String(30), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("sensitivity", sa.String(20), nullable=False),
        sa.Column("valid_from", TS),
        sa.Column("valid_to", TS),
        sa.Column("expires_at", TS),
        sa.Column("superseded_by", sa.Uuid()),
        sa.Column("importance", sa.Float(), nullable=False),
        sa.Column("access_count", sa.Integer(), nullable=False),
        sa.Column("last_accessed_at", TS),
        sa.Column("embedding", Embedding()),
        sa.Column("embed_model", sa.String(200)),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_memory_items_kind", "memory_items", ["kind"])
    op.create_index("ix_memory_items_status", "memory_items", ["status"])
    if pg:
        # Russian morphology for the lexical half of hybrid search.
        op.execute("CREATE INDEX ix_memory_items_fts ON memory_items "
                   "USING gin (to_tsvector('russian', content))")
    op.create_table(
        "memory_sources",
        sa.Column("id", SeqType, primary_key=True, autoincrement=True),
        sa.Column("memory_id", sa.Uuid(),
                  sa.ForeignKey("memory_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_type", sa.String(30), nullable=False),
        sa.Column("source_ref", sa.String(300), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("observed_at", TS, nullable=False),
    )
    op.create_index("ix_memory_sources_memory_id", "memory_sources", ["memory_id"])
    op.create_table(
        "memory_history",
        sa.Column("id", SeqType, primary_key=True, autoincrement=True),
        sa.Column("memory_id", sa.Uuid(), nullable=False),
        sa.Column("op", sa.String(30), nullable=False),
        sa.Column("before", JSONType),
        sa.Column("after", JSONType),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_memory_history_memory_id", "memory_history", ["memory_id"])


def downgrade() -> None:
    op.drop_table("memory_history")
    op.drop_table("memory_sources")
    op.drop_table("memory_items")
    with op.batch_alter_table("chats") as batch:
        batch.drop_column("memory_upto")
