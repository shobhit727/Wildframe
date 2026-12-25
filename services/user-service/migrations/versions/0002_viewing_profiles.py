"""viewing profiles, account PIN, adult evidence, guardian declarations

Every account already known to this service gets one adult profile. An account
with no row here yet gets it when its profiles are first read.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "viewing_profiles",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("account_user_id", _UUID, nullable=False),
        sa.Column("slot", sa.Integer()),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("avatar_key", sa.String(50)),
        sa.Column("birth_year", sa.Integer()),
        sa.Column("birth_month", sa.Integer()),
        sa.Column("age_limit", sa.Integer()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False),
        sa.Column("created_country", sa.String(2)),
        sa.Column("created_at", _TIME, nullable=False),
        sa.Column("updated_at", _TIME, nullable=False),
        sa.UniqueConstraint("account_user_id", "slot", name="uq_viewing_profiles_slot"),
        sa.CheckConstraint("slot BETWEEN 1 AND 5", name="ck_viewing_profiles_slot"),
        sa.CheckConstraint("kind IN ('adult', 'teen')", name="ck_viewing_profiles_kind"),
        sa.CheckConstraint(
            "status IN ('active', 'locked', 'deleted')", name="ck_viewing_profiles_status"
        ),
    )
    op.create_index("idx_viewing_profiles_account", "viewing_profiles", ["account_user_id"])
    op.create_table(
        "account_pins",
        sa.Column("account_user_id", _UUID, primary_key=True),
        sa.Column("pin_hash", sa.String(255)),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("lockouts", sa.Integer(), nullable=False),
        sa.Column("locked_until", _TIME),
    )
    op.create_table(
        "adult_evidence",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("account_user_id", _UUID, nullable=False),
        sa.Column("method", sa.String(30), nullable=False),
        sa.Column("source_ref", sa.String(255)),
        sa.Column("country", sa.String(2)),
        sa.Column("obtained_at", _TIME, nullable=False),
        sa.Column("revoked_at", _TIME),
    )
    op.create_index("idx_adult_evidence_account", "adult_evidence", ["account_user_id"])
    op.create_table(
        "guardian_declarations",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("profile_id", _UUID, nullable=False),
        sa.Column("account_user_id", _UUID, nullable=False),
        sa.Column("text_version", sa.String(20), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("method", sa.String(30), nullable=False),
        sa.Column("given_at", _TIME, nullable=False),
        sa.Column("withdrawn_at", _TIME),
    )
    op.create_index(
        "idx_guardian_declarations_account", "guardian_declarations", ["account_user_id"]
    )
    op.execute("""
        INSERT INTO viewing_profiles
            (id, account_user_id, slot, kind, name, status, token_version, created_at, updated_at)
        SELECT gen_random_uuid(), user_id, 1, 'adult', 'Profile 1', 'active', 0, now(), now()
        FROM (
            SELECT user_id FROM user_profiles
            UNION SELECT user_id FROM user_preferences
            UNION SELECT user_id FROM user_devices
            UNION SELECT user_id FROM user_subscription_profiles
        ) AS accounts
        """)


def downgrade() -> None:
    op.drop_table("guardian_declarations")
    op.drop_table("adult_evidence")
    op.drop_table("account_pins")
    op.drop_table("viewing_profiles")
