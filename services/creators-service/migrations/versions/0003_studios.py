"""studios, members, title grants, invitations and the studio log

Every creator account, and every contracted invitation that has no account yet,
becomes a studio whose id is the user's id, with that user as its owner.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-25 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("OWNER", "PUBLISHER", "UPLOADER", "ANALYST", "FINANCE")

COPY_STUDIOS = """
INSERT INTO studios (id, name, country, status, contract_reference,
                     two_person_approval, created_at, updated_at)
SELECT COALESCE(a.user_id, i.user_id),
       COALESCE(a.display_name, ''),
       COALESCE(a.region_code, ''),
       CAST(CASE
              WHEN i.status = 'ENDED' THEN 'ENDED'
              WHEN i.status = 'SUSPENDED' OR a.is_active IS FALSE THEN 'SUSPENDED'
              WHEN i.user_id IS NULL THEN 'PENDING'
              ELSE 'ACTIVE'
            END AS studiostatus),
       COALESCE(i.contract_reference, ''),
       FALSE,
       COALESCE(a.created_at, i.created_at, timezone('utc', now())),
       timezone('utc', now())
FROM creator_accounts a
FULL OUTER JOIN creator_invitations i ON i.user_id = a.user_id
WHERE a.user_id IS NOT NULL OR i.contract_reference <> ''
"""

COPY_OWNERS = """
INSERT INTO studio_members (studio_id, user_id, role, all_titles, status, created_at, updated_at)
SELECT id, id, 'OWNER', TRUE, 'ACTIVE', created_at, updated_at FROM studios
"""


def upgrade() -> None:
    role = postgresql.ENUM(*ROLES, name="studiorole", create_type=False)
    role.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "studios",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("country", sa.String(length=8), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "ACTIVE", "SUSPENDED", "ENDED", name="studiostatus"),
            nullable=False,
        ),
        sa.Column("contract_reference", sa.String(length=255), nullable=False),
        sa.Column("kms_key_arn", sa.String(length=2048), nullable=True),
        sa.Column("two_person_approval", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "studio_members",
        sa.Column("studio_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role", role, nullable=False),
        sa.Column("all_titles", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Enum("ACTIVE", "REMOVED", name="memberstatus"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["studio_id"], ["studios.id"]),
        sa.PrimaryKeyConstraint("studio_id", "user_id"),
    )
    op.create_index(op.f("ix_studio_members_user_id"), "studio_members", ["user_id"])
    op.create_table(
        "studio_title_grants",
        sa.Column("studio_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("content_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["studio_id"], ["studios.id"]),
        sa.PrimaryKeyConstraint("studio_id", "user_id", "content_id"),
    )
    op.create_table(
        "studio_invitations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("studio_id", sa.UUID(), nullable=False),
        sa.Column("email_hash", sa.String(length=64), nullable=False),
        sa.Column("role", role, nullable=False),
        sa.Column("all_titles", sa.Boolean(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("invited_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["studio_id"], ["studios.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_studio_invitations_studio_id"), "studio_invitations", ["studio_id"]
    )
    op.create_table(
        "studio_audit_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("studio_id", sa.UUID(), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("object_type", sa.String(length=32), nullable=False),
        sa.Column("object_id", sa.UUID(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("source_ip", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_studio_audit_studio_created", "studio_audit_events", ["studio_id", "created_at"]
    )
    op.execute("""CREATE OR REPLACE FUNCTION studio_audit_events_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'studio_audit_events is append only';
        END $$""")
    op.execute("""CREATE TRIGGER studio_audit_events_append_only
        BEFORE UPDATE OR DELETE ON studio_audit_events
        FOR EACH ROW EXECUTE FUNCTION studio_audit_events_append_only()""")
    op.execute(COPY_STUDIOS)
    op.execute(COPY_OWNERS)


def downgrade() -> None:
    op.drop_table("studio_audit_events")
    op.execute("DROP FUNCTION IF EXISTS studio_audit_events_append_only()")
    op.drop_table("studio_invitations")
    op.drop_table("studio_title_grants")
    op.drop_table("studio_members")
    op.drop_table("studios")
    for name in ("studiostatus", "studiorole", "memberstatus"):
        sa.Enum(name=name).drop(op.get_bind(), checkfirst=True)
