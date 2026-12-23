# ADR-0014: Personalised ads only for consenting adults

| Field | Value |
|---|---|
| Status | **Accepted** (owner decision) |
| Date | 2026-12-23 |
| Implementation | **Decided, not built.** |

## Context

The free plan carries ads, and minors use the service through profiles in an adult's account.

## Decision

Adults who consented can get personalised ads. Minors never get personalised ads: an ad may relate only to the title being watched, never to viewing history or predictions.

## Rejected

- Personalised ads for everyone: the owner excludes minors.
- No personalisation for anyone: the owner wants it for adults.

## Consequences

Ad selection has to know the profile type and the consent state, and fall back to contextual ads when either is unknown.
