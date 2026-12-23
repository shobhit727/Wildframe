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

## Rejected

- Keeping an open contribution process: it conflicts with the proprietary licence.

## Consequences

Open outside pull requests (for example #1357) are not merged; the project fixes the issue itself (#1384 for #1242). Automated dependency updates are not affected. The repository visibility setting is a separate owner step (`oner-task.md`).
