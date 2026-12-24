"""parked content events and per-message attempt counts (#1353)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "parked_content_events",
        sa.Column("content_id", sa.UUID(), nullable=False),
        sa.Column("topic", sa.String(100), nullable=False),
        sa.Column("last_error", sa.String(500), nullable=False),
        sa.Column("parked_at", sa.DateTime(), nullable=False),
        sa.Column("first_parked_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("content_id"),
    )


    op.create_table(
        "content_event_attempts",
        sa.Column("topic", sa.String(100), nullable=False),
        sa.Column("event_partition", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("event_offset", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("topic", "event_partition", "event_offset"),
    )


def downgrade() -> None:
    op.drop_table("content_event_attempts")
    op.drop_table("parked_content_events")
