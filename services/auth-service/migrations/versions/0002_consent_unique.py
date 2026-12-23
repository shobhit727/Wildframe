"""consent_records: unique (user_id, consent_type, jurisdiction)

Replaces the hand-run ``sql/0001_consent_unique.sql`` (PR #1257 / #1239).
POST /privacy/consent inserts with ON CONFLICT against this constraint; without
it the insert fails with "no unique or exclusion constraint matching the ON
CONFLICT specification".

Existing databases may hold duplicate rows from the old check-then-insert race.
The upgrade deletes them first, keeping the NEWEST per key (latest created_at,
ties broken by id). The delete is irreversible; ``downgrade`` drops the
constraint only. Back up first if the old rows matter. Preview:

    SELECT id, user_id, consent_type, jurisdiction, granted, created_at
      FROM (SELECT *, row_number() OVER (
                   PARTITION BY user_id, consent_type, jurisdiction
                   ORDER BY created_at DESC, id DESC) AS rn
              FROM consent_records) d
     WHERE rn > 1;

Idempotent: a database that scripts/init_schemas.py created after #1257 already
has the constraint, and ``alembic stamp 0001`` followed by ``upgrade head`` is a
no-op for the constraint there.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "uq_consent_record_user_type_jurisdiction"

# Plain SQL so the regression test can run exactly what the migration runs.
# One statement per entry: asyncpg cannot prepare several at once.
CONSENT_UNIQUE_STATEMENTS = (
    "LOCK TABLE consent_records IN SHARE ROW EXCLUSIVE MODE",
    """
DELETE FROM consent_records
 WHERE id IN (
    SELECT id
      FROM (SELECT id,
                   row_number() OVER (
                       PARTITION BY user_id, consent_type, jurisdiction
                       ORDER BY created_at DESC, id DESC
                   ) AS rn
              FROM consent_records) ranked
     WHERE rn > 1
 )
""",
    f"""
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = '{CONSTRAINT}'
           AND conrelid = 'consent_records'::regclass
    ) THEN
        ALTER TABLE consent_records
            ADD CONSTRAINT {CONSTRAINT}
            UNIQUE (user_id, consent_type, jurisdiction);
    END IF;
END
$$
""",
)


def upgrade() -> None:
    for statement in CONSENT_UNIQUE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute(f"ALTER TABLE consent_records DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
