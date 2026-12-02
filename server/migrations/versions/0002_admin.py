"""Admin panel: device roles, runtime settings, encrypted secrets.

Revision ID: 0002_admin
Revises: 0001_core
Create Date: 2026-12-01
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_admin"
down_revision: str | None = "0001_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    # Existing devices were created by the server owner via CLI -> admin.
    with op.batch_alter_table("devices") as batch:
        batch.add_column(sa.Column("role", sa.String(20), nullable=False,
                                   server_default="admin"))
    with op.batch_alter_table("devices") as batch:
        batch.alter_column("role", server_default=None)

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", JSONType, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("updated_by", sa.Uuid()),
    )
    op.create_table(
        "secrets",
        sa.Column("name", sa.String(100), primary_key=True),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("hint", sa.String(20), nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("secrets")
    op.drop_table("app_settings")
    with op.batch_alter_table("devices") as batch:
        batch.drop_column("role")
