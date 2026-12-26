"""consent_records: unique (user_id, consent_type, jurisdiction)

Replaces the hand-run ``sql/0001_consent_unique.sql`` (PR #1257 / #1239).
POST /privacy/consent inserts with ON CONFLICT against this constraint; without
it the insert fails with "no unique or exclusion constraint matching the ON
CONFLICT specification".

Existing databases may hold duplicate rows from the old check-then-insert race.
The upgrade keeps one row per key: the one changed LAST
(greatest of created_at, updated_at), a withdrawal winning a tie. Every other
row is copied to ``consent_records_archive`` and then deleted. ``downgrade``
drops the constraint, and the archive only if it is empty. Preview:

    SELECT * FROM (SELECT *, row_number() OVER (
               PARTITION BY user_id, consent_type, jurisdiction
               ORDER BY GREATEST(created_at, updated_at) DESC,
                        (withdrawn_at IS NOT NULL OR NOT granted) DESC, id DESC) AS rn
          FROM consent_records) d
     WHERE rn > 1;

The table is locked ACCESS EXCLUSIVE before anything is read, so a request cannot
read a row and then deadlock writing it. lock_timeout makes a busy table fail the
migration (the Job retries) instead of queueing every request behind it.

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

_COLUMNS = (
    "id, user_id, consent_type, jurisdiction, granted, granted_at, withdrawn_at, "
    "withdrawal_reason, version, ip_address, user_agent, consent_metadata, "
    "created_at, updated_at, is_active"
)

# Plain SQL so the regression test can run exactly what the migration runs.
# One statement per entry: asyncpg cannot prepare several at once.
CONSENT_UNIQUE_STATEMENTS = (
    "SET LOCAL lock_timeout = '5s'",
    "LOCK TABLE consent_records IN ACCESS EXCLUSIVE MODE",
    """
CREATE TABLE IF NOT EXISTS consent_records_archive (
    user_id UUID NOT NULL,
    consent_type VARCHAR(100) NOT NULL,
    jurisdiction VARCHAR(100) NOT NULL,
    granted BOOLEAN NOT NULL,
    granted_at TIMESTAMPTZ,
    withdrawn_at TIMESTAMPTZ,
    withdrawal_reason VARCHAR(255),
    version VARCHAR(50) NOT NULL,
    ip_address VARCHAR(45),
    user_agent TEXT,
    consent_metadata TEXT,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    is_active BOOLEAN NOT NULL,
    PRIMARY KEY (id)
)
""",
    "CREATE INDEX IF NOT EXISTS ix_consent_records_archive_user_id "
    "ON consent_records_archive (user_id)",
    f"""
WITH ranked AS (
    SELECT id,
           row_number() OVER (
               PARTITION BY user_id, consent_type, jurisdiction
               ORDER BY GREATEST(created_at, updated_at) DESC,
                        (withdrawn_at IS NOT NULL OR NOT granted) DESC,
                        id DESC
           ) AS rn
      FROM consent_records
), removed AS (
    DELETE FROM consent_records
     WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
 RETURNING {_COLUMNS}
)
INSERT INTO consent_records_archive ({_COLUMNS})
SELECT {_COLUMNS} FROM removed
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
    # An archive holding rows is kept: they are legal records.
    op.execute(
        """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM consent_records_archive) THEN
        DROP TABLE consent_records_archive;
    END IF;
END
$$
"""
    )
    op.execute(f"ALTER TABLE consent_records DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
