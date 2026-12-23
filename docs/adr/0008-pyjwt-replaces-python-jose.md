# ADR-0008: PyJWT replaces python-jose

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1303; #1352 then #1354). `main` still uses python-jose. |

## Context

python-jose is unmaintained and has security alerts with no patched release (#1303).

## Decision

Services import JWT errors through `wildframe_auth` (#1352), then the SDK and auth-service verify and sign with PyJWT, RS256 only (#1354).

## Rejected

- Staying on python-jose: no fix will be published.
- Swapping the library in one step: the staged change puts the algorithm-confusion tests in place first.

## Consequences

A token with a future `iat` beyond the leeway is rejected. Post-quantum token signing depends on this work (ADR-0002, #1383).
