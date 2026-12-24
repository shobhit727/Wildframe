# ADR-0005: Removed content is hidden, its files are kept

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | **Open**, draft (#1263). Restoring removed content is not implemented. |

## Context

The owner decided that content an admin removes must not be listed, searchable or reachable by users, and that the stored files must not be deleted.

## Decision

Admin "removed" archives the title through the existing publish path, which also removes it from search. No database row and no S3 object is deleted.

## Rejected

- Deleting the data: the owner requires that it stays in object storage.
- A new status value: the existing `archived` status does the job without a schema change.

## Consequences

Storage for removed titles keeps costing money. #1342 (merged) already stops removed and unpublished titles from being re-indexed or returned by `GET /content/{id}`; it is not the whole of this decision.
