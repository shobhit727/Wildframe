# ADR-0013: Adult account holders, with adult and teen profiles

| Field | Value |
|---|---|
| Status | **Accepted** (owner decision) |
| Date | 2026-12-23 |
| Implementation | **Partly built**: profiles, the sign-up age rule and the account PIN ([ADR-0024](0024-viewing-profiles.md)). Profile tokens, ratings and the web selector are not. |

## Context

Teenagers are to be able to watch; under-13s are not admitted. Nearly all titles are rated 14+ or higher, and there is no sexual content.

## Decision

Account holders are adults, and a payment card check, without a charge, is the proof of that. An account has several profiles in a profile selector, adult and teen. Teen profiles are for ages 13 to 17 (owner, 2026-12-24), inside an adult's account.

At launch there is no free plan ([ADR-0021](0021-paid-only-at-launch.md)): teen profiles need a paid account held by an adult.

Off until months 7 to 12. From the start of the free plan, "limited until card check" (owner, 2026-12-24): without a card, titles up to 14+ with non-personalised ads only. Adding a card, without being charged, unlocks 16+ and 18+ titles and the creation of teen profiles.

## Rejected

- Separate accounts for minors: the adult stays the account holder.
- Admitting under-13s: the catalogue is not made for them.
- Another proof of adulthood: the owner chose the card check, reasoning that children do not normally have access to payment cards.
- Requiring payment as the check: free users are not charged.

## Consequences

Profile-level settings, not the account, decide what a minor sees. This record makes no claim that a card check meets any particular requirement.
