"""Billing metrics for the "we stopped charging" guarantee."""

from prometheus_client import Counter, Gauge

CANCELLATION_FAILURES = Counter(
    "billing_cancellation_failures_total",
    "Cancellation requests that did not cancel at Stripe (the user was told so).",
    ["reason"],
)

CANCEL_DRIFT = Gauge(
    "billing_stripe_cancel_drift",
    "Users cancelled here whose billing is not confirmed stopped, at the last reconciliation.",
    ["state"],
)

DUPLICATE_SUBSCRIPTIONS = Counter(
    "billing_duplicate_subscriptions_total",
    "Checkouts after which a user was found paying two subscriptions.",
)

# Series must exist at 0, or increase() does not see the first failure.
for _reason in ("stripe_error", "subscription_not_found"):
    CANCELLATION_FAILURES.labels(reason=_reason)
