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

## Writing access

One function, `sync_access`, writes a user's access from Stripe. Webhooks and
the reconciler only trigger it: an event says whom to ask about, never what is
true. It takes a per-user lock, then reads every subscription of the user's
Stripe customers, then writes, so an older answer cannot overwrite a newer one.

- `active` and `trialing` give access. `past_due` only keeps access the user has.
  Every other status, or a pending cancellation whose period is over, gives none.
- The row stays on its subscription unless another is better: paid before past
  due, then renewing before cancellation pending.
- Access ends only when Stripe answered about the row's subscription, or the
  event's, and none gives it.

## Triggers

| Trigger | Effect |
|---|---|
| `checkout.session.completed` | check for a second subscription, then `sync_access` |
| `customer.subscription.updated` / `deleted` | `sync_access`; `deleted` for nobody known records the end |
| cancel request | set `cancel_at_period_end` at Stripe on every live subscription, including customers found through recorded invoices, then record it |
| read of `GET /subscription` | `access_ends_at` in the past ends access |
| reconciliation (a minute after start, then hourly) | lists Stripe's subscriptions, runs `sync_access` for every user who could differ, reports the rest |

## Cancelled here only

Before cancellation reached Stripe, cancelling or choosing the free tier changed
only this database. Migration `0003` marks those rows
(`legacy_cancel_suspect`). While Stripe still renews one, the user has access,
`GET /subscription` answers `billed_after_cancel: true`, and every run reports
the user id (`still_billing`). The mark clears when Stripe reports the
subscription ended or pending cancellation, or when the owner clears it. Nothing
is cancelled or refunded automatically.

## Crash points

| Crash after | Recovery |
|---|---|
| Customer created, not stored | same idempotency key returns the same customer |
| session created, not stored | same idempotency key returns the same session |
| payment, before the webhook | Stripe redelivers, or reconciliation; a second checkout is refused meanwhile |
| Stripe accepted a cancel or resume, answer or commit lost | `updated` event or reconciliation copies it |
| an event lost or given up after three attempts | reconciliation |

## Limits

- The user's lock and row are held while Stripe is read.
- A payer is named only by ids written into Stripe (metadata, checkout
  reference) or a stored customer. Billing has no lookup of users by email, so
  anyone else is reported (`unmatched`) with the Stripe customer id.
- Reconciliation checks users one at a time, in every replica.
- Two live subscriptions for one user are alerted, never refunded automatically.
