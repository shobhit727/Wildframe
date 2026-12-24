# ADR-0006: Cancellation takes effect at period end and reaches Stripe

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-23 |
| Implementation | **Open** (#1373, stacked on draft #1349; issue #1370). On `main`, cancelling does not yet cancel at Stripe. |

## Context

Cancelling in Wildframe only rewrote the local row, so the card kept being charged.

## Decision

Cancel sets `cancel_at_period_end` on every live Stripe subscription. Access lasts until the paid period ends. If Stripe fails, the user is told it was not cancelled and nothing is recorded.

## Rejected

- Immediate cancellation: the user has paid for the period.
- Recording the cancellation locally when Stripe fails: the user would believe billing had stopped.

## Consequences

Do not launch paid plans before #1349 and #1373 are merged.
