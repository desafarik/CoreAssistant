"""Chat summary watermark: messages up to this time are folded into chats.summary.

Revision ID: 0006_chat_summary
Revises: 0005_tasks_jobs
Create Date: 2026-12-02
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_chat_summary"
down_revision: str | None = "0005_tasks_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chats") as batch:
        batch.add_column(sa.Column("summary_upto", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chats") as batch:
        batch.drop_column("summary_upto")
