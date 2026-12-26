# ADR-0004: Logout revokes the access token at once

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | auth-service (#1288) and the shared verifier (#1346). |

## Context

The owner decided that logout must end access immediately.

## Decision

`POST /api/v1/auth/logout` ends the whole session, in one idempotent call. Each sign-in is one row in `auth_sessions`, and its `sid` is carried by every access and refresh token issued from it. Logout with any of them ends the row: older access tokens, newer ones, and a refresh token minted by a refresh sent at the same moment are all refused.

Tokens issued before sessions had ids keep working until they expire. A refresh token of that kind gets a session id derived from itself, so logging out with it still reaches its successors. An older access token has no `sid` and ends only when it is sent to logout.

## Rejected

- Letting the access token run until it expires: the owner requires immediate revocation.
- Revoking only the credentials handed to logout: a refresh racing the logout, or an earlier access token of the session, would keep working.
- `allkeys-lru` or `volatile-ttl` on Redis: both drop revocations when memory is full, and a logged-out token then works again.

## Consequences

auth-service writes the revoked access token's digest and the session id to Redis, each expiring when the tokens it covers have, and the shared verifier (`wildframe_auth`) looks every access token up after checking its signature. The list is in logical database 0 of `REDIS_URL` (`REVOCATION_REDIS_URL` can point it at a separate Redis), because services use different databases for their own data.

If Redis cannot be reached, verification fails closed: authenticated requests answer `503`, and logout answers `503` so the client retries. A dropped connection is retried once. Letting requests through would undo the decision for as long as the outage lasts, and an outage is when it cannot be noticed. Anonymous routes are unaffected. The cost is one `EXISTS` per authenticated request.

The Redis holding the list runs with `noeviction` (Terraform sets it). A full Redis then refuses writes: logout answers `503`, sign-in limits refuse, and caches are skipped. An alarm fires at 70% memory, and every entry written has an expiry.

PostgreSQL keeps the same revocations. auth-service writes them to Redis at start and every `REVOCATION_REFILL_SECONDS`, so after Redis restarts empty, the services that verify locally accept logged-out tokens for at most that long. auth-service, and services that ask it, refuse them throughout.
