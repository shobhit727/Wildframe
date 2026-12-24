# Billing state: events, order, crash points

Invariants: **paid means access; ended means no access.**
Tested by `services/billing-service/tests/test_billing_state_machine.py` (every
delivery order, with duplicates and with `deleted` landing during a Stripe call).

## States of a user's row

| State | Row | Access |
|---|---|---|
| none / free | tier AVOD | free tier |
| paid | ACTIVE, SVOD | yes |
| cancel pending | ACTIVE, `cancel_at_period_end`, `access_ends_at` | until `access_ends_at` |
| ended | CANCELLED, AVOD | no |

## Events

| Event | Effect |
|---|---|
| `checkout.session.completed` | ask Stripe (status, other subscriptions), then in one transaction: refuse if the id is recorded ended, else grant |
| `customer.subscription.updated` | ignored if older than the last event of that subscription; a re-grant is confirmed with Stripe; copies the pending cancellation and period end |
| `customer.subscription.deleted` | record the id in `stripe_subscription_states` (even with no row); if it is the current one, move the row to another charging subscription, else end access |
| cancel request | set `cancel_at_period_end` at Stripe, then record it |
| read of `GET /subscription` | `access_ends_at` in the past ends access, with or without `deleted` |
| hourly reconciliation | ends access Stripe says is over; copies pending cancellation and period end; reports the rest |

## Order and locks

- `stripe_subscription_states` is per subscription: its timestamps order events
  and `ended_at` is permanent. An ended id is never granted again.
- Every grant checks `ended_at` in its own transaction, under
  `pg_advisory_xact_lock` on the subscription id.
- No row lock is held while calling Stripe, and no transaction stays open
  across the calls of cancel, checkout and webhooks.
- Subscriptions are found by stored id and by listing the user's customers
  (`stripe_customers`). Stripe Search is not used: it is not available to
  businesses in India.

## Crash points

| Crash after | Recovery |
|---|---|
| Customer created, not stored | same idempotency key returns the same customer |
| session created, not stored | same idempotency key returns the same session |
| payment, before the webhook | Stripe redelivers; a second checkout is refused meanwhile |
| Stripe accepted a cancel or resume, answer or commit lost | `updated` event or reconciliation copies it |
| `deleted` never delivered | `access_ends_at`, or reconciliation |

## Limits

- Reconciliation grants access again only when the row's own subscription has
  ended and another still charges. Other "cancelled here, billed there" rows are
  alerted (`still_billing`) for a person to resolve.
- Reconciliation checks rows one at a time, in every replica.
- Two live subscriptions for one user are alerted, never refunded automatically.
