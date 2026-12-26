# ADR-0006: Cancellation takes effect at period end and reaches Stripe

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | #1373 (base: #1349); rules in [billing-state.md](../billing-state.md). |

## Context

Cancelling in Wildframe only rewrote the local row, so the card kept being charged.

## Decision

Cancel sets `cancel_at_period_end` on every live Stripe subscription. Access lasts until the paid period ends. If Stripe fails, the user is told it was not cancelled and nothing is recorded.

## Rejected

- Immediate cancellation: the user has paid for the period.
- Recording the cancellation locally when Stripe fails: the user would believe billing had stopped.

## Consequences
