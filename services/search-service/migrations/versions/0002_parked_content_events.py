"""parked_content_events: content events awaiting reconciliation (#1353)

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
        sa.PrimaryKeyConstraint("content_id"),
    )


def downgrade() -> None:
    op.drop_table("parked_content_events")
