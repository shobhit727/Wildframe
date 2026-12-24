# ADR-0004: Logout revokes the access token at once

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | auth-service (#1288) and the shared verifier (#1346). |

## Context

The owner decided that logout must end access immediately. #1288 implements it.

## Decision

`POST /api/v1/auth/logout` revokes every credential supplied, refresh and access token, in one idempotent call.

## Rejected

- Letting the access token run until it expires: the owner requires immediate revocation.

## Consequences

auth-service writes a digest of the revoked access token to Redis, expiring with the token, and the shared verifier (`wildframe_auth`) looks every access token up after checking its signature. The list is in logical database 0 of `REDIS_URL` (`REVOCATION_REDIS_URL` overrides it), because services use different databases for their own data.

If Redis cannot be reached, verification fails closed: authenticated requests answer `503`, and logout answers `503` so the client retries. Letting requests through would undo the decision for as long as the outage lasts, and an outage is when it cannot be noticed. Anonymous routes are unaffected. The cost is one `EXISTS` per authenticated request (about 0.2 ms median on a local Redis).

Redis must not evict these keys early: run it with `noeviction` or `volatile-ttl`.
