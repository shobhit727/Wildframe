# ADR-0014: Personalised ads only for consenting adults

| Field | Value |
|---|---|
| Status | **Accepted** (owner decision) |
| Date | 2026-12-23 |
| Implementation | **Decided, not built.** |

## Context

The free plan carries ads, and teenagers use the service through profiles in an adult's account.

## Decision

Off until months 7 to 12: there are no ads at launch. These rules apply from the start of the free plan ([ADR-0021](0021-paid-only-at-launch.md)).

The owner decided on personalised ads for adults who consent and none for minors. The engineering side added that this consent is a separate choice, off by default and not part of accepting the terms; the owner has been told and has not objected.

Accounts without a card check get non-personalised ads only (ADR-0013).

Minors never get personalised ads: an ad may relate only to the title being watched, never to viewing history or predictions.

## Rejected

- Personalised ads for everyone: the owner excludes minors.
- Consent as part of accepting the terms, or on by default: not taken, following the engineering addition above.
- No personalisation for anyone: the owner wants it for adults.

## Consequences

Ad selection has to know the profile type and the choice, and fall back to non-personalised ads when either is unknown.
