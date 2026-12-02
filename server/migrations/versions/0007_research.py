"""Stage 6: research reports, sources and claims.

Revision ID: 0007_research
Revises: 0006_chat_summary
Create Date: 2026-12-02
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_research"
down_revision: str | None = "0006_chat_summary"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "research_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("depth", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("stage", sa.String(30), nullable=False),
        sa.Column("progress", JSONType, nullable=False),
        sa.Column("plan", JSONType, nullable=False),
        sa.Column("report", sa.Text(), nullable=False),
        sa.Column("stats", JSONType, nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("chat_id", sa.Uuid()),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("finished_at", TS),
    )
    op.create_index("ix_research_reports_status", "research_reports", ["status"])
    op.create_index("ix_research_reports_created_at", "research_reports", ["created_at"])
    op.create_table(
        "research_sources",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("report_id", sa.Uuid(),
                  sa.ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("snippet", sa.Text(), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
    )
    op.create_index("ix_research_sources_report_n", "research_sources", ["report_id", "n"])
    op.create_table(
        "research_claims",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("report_id", sa.Uuid(),
                  sa.ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_n", sa.Integer(), nullable=False),
        sa.Column("claim", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
    )
    op.create_index("ix_research_claims_report_id", "research_claims", ["report_id"])


def downgrade() -> None:
    op.drop_table("research_claims")
    op.drop_table("research_sources")
    op.drop_table("research_reports")
