"""copyright notices: notice details, audit trail, messages and official orders

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _time(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


NOTICE_COLUMNS = (
    ("receipt", sa.String(length=20)),
    ("claimant_name", sa.Text()),
    ("claimant_address", sa.Text()),
    ("signature", sa.Text()),
    ("country", sa.String(length=2)),
    ("work_description", sa.Text()),
    ("creator_id", sa.UUID()),
    ("decided_by", sa.UUID()),
    ("decided_at", sa.DateTime(timezone=True)),
    ("decision_reason", sa.Text()),
    ("counter_name", sa.Text()),
    ("counter_address", sa.Text()),
    ("counter_filed_at", sa.DateTime(timezone=True)),
    ("restore_due_at", sa.DateTime(timezone=True)),
    ("court_reference", sa.Text()),
    ("restored_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    for name, kind in NOTICE_COLUMNS:
        op.add_column("dmca_takedowns", sa.Column(name, kind, nullable=True))
    op.create_index("uq_dmca_receipt", "dmca_takedowns", ["receipt"], unique=True)
    op.create_index("ix_dmca_takedowns_creator_id", "dmca_takedowns", ["creator_id"])
    op.add_column("creator_strikes", sa.Column("related_notice_id", sa.UUID(), nullable=True))

    op.create_table(
        "notice_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("subject_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        _time("created_at", False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notice_events_subject_id", "notice_events", ["subject_id"])

    op.create_table(
        "notice_messages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("email_address", sa.String(length=255), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        _time("next_attempt_at", False),
        _time("sent_at"),
        _time("created_at", False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_notice_messages_due", "notice_messages", ["sent_at", "next_attempt_at"])

    op.create_table(
        "official_orders",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("authority", sa.Text(), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("content_id", sa.UUID(), nullable=True),
        sa.Column("instructions", sa.Text(), nullable=False),
        _time("received_at", False),
        _time("deadline_at", False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("title_hidden", sa.Boolean(), nullable=False),
        sa.Column("completed_by", sa.UUID(), nullable=True),
        _time("completed_at"),
        _time("created_at", False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_official_orders_due", "official_orders", ["status", "deadline_at"])


def downgrade() -> None:
    op.drop_table("official_orders")
    op.drop_table("notice_messages")
    op.drop_table("notice_events")
    op.drop_column("creator_strikes", "related_notice_id")
    op.drop_index("ix_dmca_takedowns_creator_id", table_name="dmca_takedowns")
    op.drop_index("uq_dmca_receipt", table_name="dmca_takedowns")
    for name, _ in reversed(NOTICE_COLUMNS):
        op.drop_column("dmca_takedowns", name)
