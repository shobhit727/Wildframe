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
true. No database connection, transaction or lock is held while Stripe is asked:

1. take the user's next ticket (`stripe_sync_tickets`) and commit;
2. read every subscription of the user's Stripe customers;
3. lock the user and write only if no later ticket was written. A cancel or
   resume takes a ticket too, so a read it overtook is read again.

- `active` and `trialing` give access. `past_due` only keeps access the user has.
  Every other status, or a pending cancellation whose period is over, gives none.
- The row stays on its subscription unless another is better: paid before past
  due, then renewing before cancellation pending.
- Access ends only on an answer: Stripe about the row's or the event's
  subscription (any of them for a row without one), or a signed `deleted` for a
  subscription Stripe no longer knows.

## Triggers

| Trigger | Effect |
|---|---|
| `checkout.session.completed` | check for a second subscription, then `sync_access` |
| `customer.subscription.updated` / `deleted` | `sync_access`; `deleted` for nobody known records the end |
| cancel request | stop every live subscription at Stripe (below), then record it and when it was asked |
| `charge.succeeded` | keep the card's country (ADR-0034) |
| `charge.refunded` / `refund.created` | a full refund made while the charged period was running counts (below); a part refund, or a refund of a period already over, changes nothing |
| `charge.dispute.closed` | `lost` counts (below); an open or won dispute changes nothing |
| read of `GET /subscription` | `access_ends_at` in the past ends access |
| reconciliation (a minute after start, then hourly) | lists Stripe's subscriptions, runs `sync_access` for every user who could differ, reports the rest |

## Cancel, refunds and disputes

- A refund or lost dispute that counts: if the period its charge paid for is
  still running, the subscription ends at once. If that period is over, only the
  renewal stops and access stays until the end of the period already paid (a
  failing one ends at once).
- Each charge that counts is recorded once in `billing_audits` (`ended`,
  `renewal_stopped` or `already_stopping`) and not acted on again, so the
  customer can resume or subscribe again.
- A cancel stops renewal at the period end. While a payment is failing
  (`past_due`, `unpaid`) it ends the subscription at once and turns off
  collection of its open invoices; nothing is written off.
- A subscription that existed when the user cancelled and is found renewing
  later (another customer, from before customers were stored) is stopped then,
  once. A resume made at Stripe afterwards is left alone.
- These are defaults the owner can change. Enable `charge.dispute.closed`,
  `charge.refunded`, `refund.created` and `charge.succeeded` on the Stripe
  webhook endpoint.
- A title bought once is one row per payment. A second payment for the same
  title is recorded and logged as due for a refund; a full refund of every
  payment ends the access, as does a lost dispute on it.

## Cancelled here only

Before cancellation reached Stripe, cancelling or choosing the free tier changed
only this database. Migration `0003` marks those rows
(`legacy_cancel_suspect`). While Stripe still renews one, the user has access,
`GET /subscription` answers `billed_after_cancel: true`, and every run reports
the user id (`still_billing`). The mark clears when Stripe reports the
subscription ended or pending cancellation, or when the owner clears it. Nothing
is cancelled or refunded automatically. Subscriptions bought after the recorded
cancel do not count.

## Crash points

| Crash after | Recovery |
|---|---|
| Customer created, not stored | same idempotency key returns the same customer |
| session created, not stored | same idempotency key returns the same session |
| payment, before the webhook | Stripe redelivers, or reconciliation; a second checkout is refused meanwhile |
| Stripe accepted a cancel or resume, answer or commit lost | `updated` event or reconciliation copies it |
| an event lost or given up after three attempts | reconciliation |

## Limits

- A refund or dispute event given up after three attempts is picked up by
  reconciliation, which applies the same rule to refunds of the last 45 days and
  lost disputes opened in the last 180. The local invoice's refunded amount is
  not repaired.
- Refunds of one-off title purchases end nothing here.
- A refund or dispute finds its subscription through the charge's `invoice`
  field, read back with the SDK's pinned API version (2023-10-16). A newer SDK
  may not return that field.
- A payer is named only by ids written into Stripe (metadata, checkout
  reference) or a stored customer. Billing has no lookup of users by email, so
  anyone else is reported (`unmatched`) with the Stripe customer id.
- Reconciliation checks users one at a time, in every replica.
- Two live subscriptions for one user are alerted, never refunded automatically.
