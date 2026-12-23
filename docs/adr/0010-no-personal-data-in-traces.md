# ADR-0010: No personal data in traces

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1371). Tracing is on `main` (#1315); do not send real user traffic to it before #1371 merges. |

## Context

Spans are copied to a separate store with its own access and retention, so user data there is one more place to protect and erase.

## Decision

Exported spans drop URL, query string, client address and user agent; `http.route` is kept. Query strings are cut from exception events and status text.

## Rejected

- Keeping full URLs for debugging: the route template is enough to find the failing code.

## Consequences

Debugging one request uses the request ID and logs.
