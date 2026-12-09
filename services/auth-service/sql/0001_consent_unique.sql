-- Artifact only: NOT applied by any tooling in this repo. Run it by hand, once per
-- existing auth_db, BEFORE the auth-service image that carries this change takes
-- traffic:
--
--   psql -v ON_ERROR_STOP=1 -d auth_db -f services/auth-service/sql/0001_consent_unique.sql
--
-- Why: consent_records gains UNIQUE (user_id, consent_type, jurisdiction), and
-- POST /privacy/consent inserts with ON CONFLICT DO NOTHING against it. Before this,
-- two concurrent creates both passed the route's existence check and both inserted;
-- every later lookup (GET, PATCH, withdraw) then raised MultipleResultsFound (500).
-- scripts/init_schemas.py creates the constraint on a fresh database, but create_all
-- never alters a table that already exists, so an existing database needs this file.
-- Until it runs, the new INSERT ... ON CONFLICT (user_id, consent_type, jurisdiction)
-- fails with "no unique or exclusion constraint matching the ON CONFLICT
-- specification" and POST /privacy/consent returns 500.
--
-- What it does, in one transaction: (1) blocks writers to consent_records, (2) deletes
-- duplicate rows keeping the NEWEST per (user_id, consent_type, jurisdiction) (latest
-- created_at, ties broken by id), (3) adds the constraint. The delete is irreversible,
-- so take a backup first if you want the old rows; see the SELECT below to preview
-- them. The transaction holds a SHARE ROW EXCLUSIVE lock only for as long as the
-- dedupe and index build take (consent_records is small); reads are not blocked.
--
-- Preview what will be removed (read-only; run before the script if you wish):
--   SELECT id, user_id, consent_type, jurisdiction, granted, created_at
--     FROM (SELECT *, row_number() OVER (
--                  PARTITION BY user_id, consent_type, jurisdiction
--                  ORDER BY created_at DESC, id DESC) AS rn
--             FROM consent_records) d
--    WHERE rn > 1;
--
-- Safe to run twice, and a no-op on a database init_schemas.py created.
-- Rollback: ALTER TABLE consent_records DROP CONSTRAINT uq_consent_record_user_type_jurisdiction;
-- (the deleted duplicates are not restored).

BEGIN;

LOCK TABLE consent_records IN SHARE ROW EXCLUSIVE MODE;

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
 );

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'uq_consent_record_user_type_jurisdiction'
           AND conrelid = 'consent_records'::regclass
    ) THEN
        ALTER TABLE consent_records
            ADD CONSTRAINT uq_consent_record_user_type_jurisdiction
            UNIQUE (user_id, consent_type, jurisdiction);
    END IF;
END
$$;

COMMIT;
