"""content_takedown_holds: keep a title hidden per takedown, and undo it

Revision ID: 0003_takedown_holds
Revises: 0002
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_takedown_holds"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "content_takedown_holds",
        sa.Column("hold_id", sa.UUID(), nullable=False),
        sa.Column("content_id", sa.UUID(), nullable=False),
        sa.Column("previous_status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["content_id"], ["content.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("hold_id"),
    )
    op.create_index(
        "ix_content_takedown_holds_content_id", "content_takedown_holds", ["content_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_content_takedown_holds_content_id", table_name="content_takedown_holds")
    op.drop_table("content_takedown_holds")
