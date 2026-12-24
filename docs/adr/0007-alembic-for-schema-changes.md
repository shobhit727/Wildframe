# ADR-0007: Alembic for database schema changes

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | Merged (#1335). |

## Context

No service shipped a migration tool, although the Helm chart already ran `alembic upgrade head` (#1137, #1280).

## Decision

Every database-backed service (all but api-gateway) gets Alembic with a baseline revision; schema changes are revisions.

## Rejected

- `init_schemas.py` for changes: it cannot alter an existing table.
- Hand-run SQL files: not versioned, and easy to miss at deploy time.

## Consequences

A schema change is a new revision on the current head on `main`. Existing databases must be stamped before the first upgrade; follow `docs/runbooks/database-migrations.md` and `oner-task.md`.
