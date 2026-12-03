"""Stage 8: health data from the phone (Health Connect).

Revision ID: 0009_vitals
Revises: 0008_monitors
Create Date: 2026-12-03
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_vitals"
down_revision: str | None = "0008_monitors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "vital_samples",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  primary_key=True, autoincrement=True),
        sa.Column("uid", sa.String(160), nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("start_at", TS, nullable=False),
        sa.Column("end_at", TS),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("value2", sa.Float()),
        sa.Column("text", sa.String(40), nullable=False),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("device_id", sa.Uuid()),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_vital_samples_kind_start", "vital_samples", ["kind", "start_at"])


def downgrade() -> None:
    op.drop_index("ix_vital_samples_kind_start", "vital_samples")
    op.drop_table("vital_samples")
