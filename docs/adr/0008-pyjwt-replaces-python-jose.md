# ADR-0008: PyJWT replaces python-jose

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-23 |
| Implementation | Merged (#1354). python-jose is still listed in service manifests and used by some tests (#1303). |

## Context

python-jose is unmaintained; see #1303 for why that matters.

## Decision

Services import JWT errors through `wildframe_auth`, and the SDK and auth-service verify and sign with PyJWT, RS256 only. Both stages landed with #1354.

## Rejected

- Staying on python-jose: it is unmaintained.
- Swapping the library in one step: the staged change puts the algorithm-confusion tests in place first.

## Consequences

A token with a future `iat` beyond the leeway is rejected. Post-quantum token signing depends on this work (ADR-0002, #1383).
