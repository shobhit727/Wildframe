# ADR-0011: Full E2E on main and nightly, smoke on pull requests

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1233, journeys in #1250). The workflow is advisory. |

## Context

A full real-stack run builds every image and takes a long time, and each push already starts many jobs.

## Decision

Pull requests run the `smoke` E2E suite. Pushes to `main`, a nightly run and manual dispatch run `identity`, `catalog`, `commerce`, `shipped-limits` and `browser`.

## Rejected

- Full E2E on every pull request: too slow for the CI queue.
- No E2E on pull requests: a stack that cannot start would only be found after merging.

## Consequences

A journey regression can reach `main`; watch the `main` and nightly runs.
