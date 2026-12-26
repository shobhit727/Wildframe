"""creator invitations and their audit trail

Existing creator accounts get no invitation: an admin invites each with its
contract reference before it can upload again.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24 00:00:00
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
        "creator_invitations",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("contract_reference", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum("ACTIVE", "SUSPENDED", "ENDED", name="invitationstatus"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "creator_access_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("contract_reference", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_creator_access_events_user_id"), "creator_access_events", ["user_id"])


def downgrade() -> None:
    op.drop_table("creator_access_events")
    op.drop_table("creator_invitations")
    sa.Enum(name="invitationstatus").drop(op.get_bind(), checkfirst=True)
