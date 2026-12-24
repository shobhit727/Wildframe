# ADR-0007: Alembic for database schema changes

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1335). Until it merges, `main` uses `init_schemas.py` and hand-run SQL. |

## Context

No service shipped a migration tool, although the Helm chart already ran `alembic upgrade head` (#1137, #1280).

## Decision

Every database-backed service (all but api-gateway) gets Alembic with a baseline revision; schema changes are revisions.

## Rejected

- `init_schemas.py` for changes: it cannot alter an existing table.
- Hand-run SQL files: not versioned, and easy to miss at deploy time.

## Consequences

Existing databases must be stamped before the first upgrade; follow the steps in #1335 and `oner-task.md`.
