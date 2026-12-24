# ADR-0004: Logout revokes the access token at once

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | Merged (#1288). Services that verify tokens locally are not covered (#1346, open). |

## Context

The owner decided that logout must end access immediately.

## Decision

`POST /api/v1/auth/logout` revokes every credential supplied, refresh and access token, in one idempotent call.

## Rejected

- Letting the access token run until it expires: the owner requires immediate revocation.

## Consequences

#1288 does not cover every service; the remaining part is tracked in #1346 and must not be reported as done.
