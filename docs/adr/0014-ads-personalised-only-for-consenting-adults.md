# ADR-0014: Personalised ads only for consenting adults

| Field | Value |
|---|---|
| Status | **Accepted** (owner decision) |
| Date | 2026-12-23 |
| Implementation | **Decided, not built.** |

## Context

The free plan carries ads, and teenagers use the service through profiles in an adult's account.

## Decision

Personalised ads need a separate choice by an adult, off by default; accepting the terms is not that choice. Accounts without a card check get non-personalised ads only (ADR-0013).

Minors never get personalised ads: an ad may relate only to the title being watched, never to viewing history or predictions.

## Rejected

- Personalised ads for everyone: the owner excludes minors.
- Treating acceptance of the terms as the choice, or having it on by default: the choice is separate and off until made.
- No personalisation for anyone: the owner wants it for adults.

## Consequences

Ad selection has to know the profile type and the choice, and fall back to non-personalised ads when either is unknown.
