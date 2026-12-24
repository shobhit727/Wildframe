# Runbook: database migrations (Alembic)

Applies to the 14 database-backed services (everything under `services/` except
`api-gateway`). Each service owns one database and one Alembic history:
`services/<svc>/alembic.ini`, `services/<svc>/migrations/`.

## How migrations run in a cluster

The Helm chart renders one `<svc>-migrate` Job per database-backed service
(`infrastructure/helm/wildframe/templates/migration-job.yaml`). It runs
`alembic upgrade head` in the service's own image, as a `pre-install` hook
(and `pre-upgrade` once `migration.hook` is changed accordingly), one Job at a
time (hook weights). A failed Job fails the release; with `--atomic` Helm rolls
back. The Job gets `DATABASE_URL` and `ENVIRONMENT` only; `migrations/env.py`
reads the URL from the service's own settings.

Schemas are never created by the running services. There is no `create_all` at
service start-up (see "Why start-up does not create tables" below).

## Consent archive retention

Auth revision `0002` moves duplicate consent rows to `consent_records_archive`
(they hold IP address and user agent). Keep them at least 7 years from
`archived_at`; nothing purges them automatically. This period is a default that
needs legal sign-off, and a user erasure request must consider this table too.

## Routine release

1. Merge. CI has already run `alembic check` and `tests/test_migrations.py` for
   the service, against a real PostgreSQL.
2. Deploy. The migration Job runs first; watch it:
   `kubectl -n <ns> logs job/<svc>-migrate`.
3. Verify the version: `kubectl -n <ns> run --rm -it psql --image=postgres:15 -- psql "$URL" -c "select * from alembic_version"`.
   The value equals the newest file in `services/<svc>/migrations/versions/`.

## First time on an existing database (adopt with `stamp`)

A database created by `scripts/init_schemas.py`, `scripts/schema_bootstrap.py`
or compose-smoke already has the baseline schema. Do not run the baseline on it
(`CREATE TABLE` fails). Record it instead, once per database:

```bash
cd services/<svc>
export DATABASE_URL=postgresql+asyncpg://...
alembic stamp 0001 && alembic upgrade head   # one step, never stamp alone
alembic check   # must print "No new upgrade operations detected"
```

Never `stamp head`: it records later revisions without running them (auth `0002`
would be skipped and `POST /privacy/consent` would fail).

`stamp` only writes the `alembic_version` row; it does not look at the schema.
`alembic check` is the verification: any difference means the database was
behind the models (for example it predates a hand-run `sql/*.sql` script, see
below). Fix the database, then re-check. After that, normal `upgrade head`
works.

In the cluster, override `migration.command` for the adopting release with
`["sh","-c","alembic stamp 0001 && alembic upgrade head"]`, then restore it.
Never release a stamp-only command: the new pods would roll out without auth
`0002`, and consent POSTs would fail until `upgrade head` ran. Restore the
default right after, so a later release does not stamp the database back to
`0001`.

Databases that do not exist yet (new environments, fresh volumes) need no
stamp: `alembic upgrade head` builds the whole schema.

## Hand-run SQL scripts that predate Alembic

| Script | Where it lives in Alembic history |
|---|---|
| `services/analytics-service/sql/0001_client_event_key.sql` | Already part of the baseline `0001`: the models on `main` contain `client_event_key` and its unique indexes. An existing analytics DB must have had the script applied **before** `alembic stamp 0001`; `alembic check` after stamping confirms it. |
| `services/media-pipeline/sql/0001_pipeline_stage_logs_status.sql` | Same: the baseline matches the current model. Apply the script to old databases before stamping. |
| `services/auth-service/sql/0001_consent_unique.sql` (PR #1257, merged) | Retired. Revision `0002` in auth-service does the same: it moves duplicate `consent_records` rows to `consent_records_archive` (keeps the last changed per user, type, jurisdiction) and adds `uq_consent_record_user_type_jurisdiction`. Idempotent, so a database `init_schemas.py` created after #1257 is unaffected. Existing `auth_db`: `alembic stamp 0001` then `alembic upgrade head`. |

New schema changes are Alembic revisions, never new `sql/` files.

## Writing a migration

See `docs/DEVELOPMENT.md` ("Database migrations"). Rules that matter in
production:

- Expand/contract: ship additive changes first (new nullable column, new table,
  `CREATE INDEX CONCURRENTLY` via `op.get_context().autocommit_block()`), deploy
  code that uses them, and drop the old thing in a later release.
- Every revision has a working `downgrade()`; the test suite exercises
  `downgrade base` then `upgrade head`.
- A NOT NULL column on a populated table needs a server default or a backfill
  step in the same revision.

## Rollback

- Last revision only: `alembic downgrade -1` (Job with `command: ["alembic","downgrade","-1"]`).
  Data removed by a downgrade (dropped columns/tables) is gone: take a snapshot
  first (see the backup runbook).
- Prefer rolling the application back and leaving an expand-only schema in
  place; additive revisions are compatible with the previous image.
- If a revision fails midway, PostgreSQL DDL is transactional, so the failed
  revision is rolled back and `alembic_version` still holds the previous value.
  Fix the revision and re-run. Exception: statements inside
  `autocommit_block()` (CONCURRENTLY) are not rolled back; drop the INVALID
  index and re-run.

## Offline SQL (review before applying)

`alembic upgrade <from>:<to> --sql` prints the SQL without connecting.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `relation "x" already exists` on `upgrade head` | The database was built by `create_all` and never stamped. Stamp (above). |
| `Can't locate revision identified by 'abc'` | The database is at a revision this image does not contain (image older than DB). Deploy the newer image or roll the DB back first. |
| `alembic check` says "New upgrade operations detected" | A model changed without a revision. `alembic revision --autogenerate -m "..."`, review, commit. |
| Job `ModuleNotFoundError` / `No 'script_location'` | Wrong working directory or image without `alembic.ini`. The command must run in `/app`. |
| Two heads | Two branches each added a revision. `alembic merge heads -m merge`. |

## Why start-up does not create tables

No service calls `create_all` at start-up (grep `create_all` in `services/*/app`
finds nothing). Table creation exists only in `scripts/schema_bootstrap.py` /
`scripts/init_schemas.py` (dev, compose-smoke) and in tests. In production the
only writer of schema is the migration Job. If a future change adds a start-up
`create_all`, gate it to `ENVIRONMENT in {development, test}`; in production it
would create tables that Alembic then fails to create and would hide a missing
migration instead of failing the release.
