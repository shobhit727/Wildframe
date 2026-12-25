# ADR-0021: Paid plan only at launch, free plan with ads later

| Field | Value |
|---|---|
| Status | **Accepted** (owner decision) |
| Date | 2026-12-24 |
| Implementation | **Decided, not built.** |

## Context

The owner decided: "Start with the first 6 months with only a paid plan and then slowly migrate to free plans with ads in the last 6 months."

## Decision

- Months 1 to 6: paid only. No free plan, no ads, no ad consent screen. An account without a paid plan can sign in, browse titles and manage the account, but cannot play anything. Buying a single title, where offered, counts as paid.
- Months 7 to 12: the free plan with ads arrives in steps, under the rules in [ADR-0013](0013-adult-accounts-with-teen-profiles.md) and [ADR-0014](0014-ads-personalised-only-for-consenting-adults.md).
- Teen profiles (13 to 17) need a paid account held by an adult.
- One server-side setting, `FREE_PLAN_ENABLED`, off by default and off in production, decides whether the free plan is offered and allows playback. The web app and the API read the same answer.
- The free-plan and ads code and data are **kept and only switched off**. Do not delete them as unused code. Their documents are kept too. Ads are not built further before the free plan's start.

## Rejected

- A free plan with ads from day one: it needs more technical and legal work before launch, and it can be added later.
- Removing the free-plan and ads code: the owner wants it kept for months 7 to 12.

## Consequences

A free trial has not been decided. No page or message may promise anything free. Until the setting exists, `main` does not follow this decision.
