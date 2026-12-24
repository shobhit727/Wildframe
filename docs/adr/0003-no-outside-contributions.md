# ADR-0003: Outside contributions are not accepted

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | Merged (#1366). |

## Context

Wildframe is proprietary software intended for enterprise deployment; the contributor documentation invited outside collaboration.

## Decision

No licence is granted. Outside pull requests and feature requests are closed without merging. Security reports still go through `SECURITY.md`.

The repository stays public for now (owner decision, 2026-12-23): public visibility brings benefits the owner wants for some time, and the owner expects CI/CD to stop if it became private. Only the contribution rules change.

## Rejected

- Keeping an open contribution process: it conflicts with the proprietary licence.
- Making the repository private: rejected for now, for the reasons above.

## Consequences

Anyone can read the code, so no secret goes into git, and unfixed security weaknesses are described only by issue or PR number. Open outside pull requests (for example #1357) are not merged; the project fixes the issue itself (#1384 for #1242). Automated dependency updates are not affected.
