"""card country; one purchase row per payment

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-27 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "card_countries",
        sa.Column("owner", sa.String(length=255), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("charged_at", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("owner"),
    )
    op.drop_index("idx_purchase_user_content", table_name="purchases")
    op.create_index("idx_purchase_user_content", "purchases", ["user_id", "content_id"])


def downgrade() -> None:
    # Fails while a title has been paid for twice; nothing is deleted for you.
    op.drop_index("idx_purchase_user_content", table_name="purchases")
    op.create_index(
        "idx_purchase_user_content", "purchases", ["user_id", "content_id"], unique=True
    )
    op.drop_table("card_countries")
