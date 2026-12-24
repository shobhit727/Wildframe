# ADR-0008: PyJWT replaces python-jose

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1303; #1354, which contains #1352: merge only #1354, then close #1352). `main` still uses python-jose. |

## Context

python-jose is unmaintained; see #1303 for why that matters.

## Decision

Services import JWT errors through `wildframe_auth`, and the SDK and auth-service verify and sign with PyJWT, RS256 only. Both stages land with #1354, which contains #1352.

## Rejected

- Staying on python-jose: it is unmaintained.
- Swapping the library in one step: the staged change puts the algorithm-confusion tests in place first.

## Consequences

A token with a future `iat` beyond the leeway is rejected. Post-quantum token signing depends on this work (ADR-0002, #1383).
