"""Billing journeys: checkout, Stripe webhook idempotency, price tampering, refund, entitlement.

Runs against a billing-service built from #1226 + #1230 + #1231 (env, single ``payout_ledger``, ``STRIPE_API_BASE``)
with a stripe-mock behind it; see ``commerce_support`` for the knobs and ``scripts/e2e/private-instances.sh`` for
a ready-made local setup. Billing is called directly: the Stripe webhook is not reachable through the gateway.

Proven able to fail (AGENTS.md 19.1): see the PR body; each break is a one-line defect injected into a scratch
copy of billing-service served on a spare port (the shared stack is never touched).
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from commerce_support import (
    Account,
    admin_account,
    billing_client,
    create_content,
    deliver,
    register,
    stripe_event,
    bearer,
)
from wfe2e import db_row, db_rows, wait_until

pytestmark = pytest.mark.billing


@pytest.fixture(scope="module")
def billing():
    with billing_client() as c:
        yield c


def _subscription(user_id: str):
    return db_row(
        "billing",
        "select tier, status, is_active, monthly_price, updated_at from subscriptions where user_id = %s",
        (user_id,),
    )


def _checkout_completed(user_id: str, tier: str = "svod", event_id: str | None = None) -> dict:
    session = {
        "id": f"cs_test_{uuid.uuid4().hex[:16]}",
        "object": "checkout.session",
        "mode": "subscription",
        "client_reference_id": user_id,
        "metadata": {"user_id": user_id, "tier": tier},
        "payment_status": "paid",
    }
    return stripe_event("checkout.session.completed", session, event_id)


def _inbox(event_id: str):
    return db_rows(
        "billing",
        "select status, attempts from stripe_webhook_events where event_id = %s",
        (event_id,),
    )


@pytest.mark.journey
def test_subscribe_checkout_then_webhook_activates_svod(client, billing):
    acct = register(client, "sub")
    # --- checkout: billing asks (stripe-mock) for a Checkout Session and hands back its URL
    r = billing.post(
        f"/api/v1/billing/subscribe/{acct.user_id}", json={"tier": "svod"}, headers=acct.headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "checkout_required" and body["tier"] == "svod"
    assert body["checkout_url"].startswith("https://"), body
    # --- a paid tier is NEVER granted by the subscribe call itself (#787): no row, no entitlement yet
    assert _subscription(acct.user_id) is None
    assert (
        billing.get(
            f"/api/v1/billing/subscription/{acct.user_id}", headers=acct.headers
        ).status_code
        == 404
    )
    # --- the signed webhook is what activates it
    event = _checkout_completed(acct.user_id)
    r = deliver(billing, event)
    assert r.status_code == 200 and r.json() == {
        "status": "ok",
        "event_id": event["id"],
        "handled": True,
    }, r.text
    sub = _subscription(acct.user_id)
    assert (
        sub is not None
        and sub["tier"] == "SVOD"
        and sub["status"] == "ACTIVE"
        and sub["is_active"] is True
    )
    assert str(sub["monthly_price"]) == "7.99"
    mine = billing.get(f"/api/v1/billing/subscription/{acct.user_id}", headers=acct.headers)
    assert (
        mine.status_code == 200
        and mine.json()["tier"] == "svod"
        and mine.json()["is_active"] is True
    )
    inbox = _inbox(event["id"])
    assert len(inbox) == 1 and inbox[0]["status"] == "PROCESSED" and inbox[0]["attempts"] == 1


@pytest.mark.journey
def test_duplicate_webhook_delivery_is_applied_once(client, billing):
    """Stripe retries: the same event id delivered again must change nothing.

    Observable proof, not "it returned 200": after the first delivery the user cancels (back to AVOD); the replay of
    the SAME ``checkout.session.completed`` must NOT re-activate SVOD, and the inbox keeps one PROCESSED row.
    """
    acct = register(client, "dup")
    event = _checkout_completed(acct.user_id)
    first = deliver(billing, event)
    assert first.json()["handled"] is True
    assert _subscription(acct.user_id)["tier"] == "SVOD"
    cancel = billing.post(f"/api/v1/billing/cancel/{acct.user_id}", headers=acct.headers)
    assert cancel.status_code == 200 and cancel.json() == {
        "status": "cancelled",
        "tier": "avod",
    }, cancel.text
    after_cancel = _subscription(acct.user_id)
    assert after_cancel["tier"] == "AVOD" and after_cancel["is_active"] is False

    replay = deliver(billing, event)
    assert replay.status_code == 200 and replay.json() == {
        "status": "ok",
        "idempotent": True,
    }, replay.text
    final = _subscription(acct.user_id)
    assert (
        final["tier"] == "AVOD" and final["is_active"] is False
    ), f"a replayed event re-applied the subscription: {final}"
    assert (
        final["updated_at"] == after_cancel["updated_at"]
    ), "a replayed event touched the subscription row"
    inbox = _inbox(event["id"])
    assert len(inbox) == 1 and inbox[0]["status"] == "PROCESSED" and inbox[0]["attempts"] == 1
    assert (
        len(db_rows("billing", "select 1 from subscriptions where user_id = %s", (acct.user_id,)))
        == 1
    )


@pytest.mark.journey
def test_concurrent_webhook_delivery_is_applied_exactly_once(client, billing):
    """The same event hits billing 8 times at once (Stripe retry racing itself): exactly ONE delivery does the work."""
    acct = register(client, "race")
    event = _checkout_completed(acct.user_id)
    with ThreadPoolExecutor(8) as pool:
        # one httpx client per thread: a shared client would serialise nothing but is not thread-safe for this use
        def post(_):
            with billing_client() as c:
                return deliver(c, event)

        results = list(pool.map(post, range(8)))
    assert [r.status_code for r in results] == [200] * 8, [r.text for r in results]
    handled = [r for r in results if r.json().get("handled") is True]
    idempotent = [r for r in results if r.json().get("idempotent") is True]
    assert len(handled) == 1 and len(idempotent) == 7, [r.json() for r in results]
    inbox = _inbox(event["id"])
    assert (
        len(inbox) == 1 and inbox[0]["status"] == "PROCESSED" and inbox[0]["attempts"] == 1
    ), inbox
    assert (
        len(db_rows("billing", "select 1 from subscriptions where user_id = %s", (acct.user_id,)))
        == 1
    )
    assert _subscription(acct.user_id)["tier"] == "SVOD"


@pytest.mark.journey
def test_milestone_tranche_release_writes_one_ledger_row_even_when_raced(client, billing):
    """Money ledger: releasing the same tranche five times at once accrues ONE payout_ledger row."""
    admin = admin_account(client)
    creator = register(client, "payee")
    r = billing.post(
        "/api/v1/billing/milestones",
        headers=admin.headers,
        json={
            "creator_id": creator.user_id,
            "project_title": "E2E short",
            "total_commitment": "1000.00",
        },
    )
    assert r.status_code == 200, r.text
    milestone_id = r.json()["milestone_id"]

    def release(_):
        with billing_client() as c:
            return c.post(
                f"/api/v1/billing/milestones/{milestone_id}/release",
                headers=admin.headers,
                json={"tranche_number": 1},
            )

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(release, range(5)))
    # a repeat release is either refused (400: tranche no longer LOCKED) or an idempotent 200 echo; never a 5xx
    assert all(r.status_code in (200, 400) for r in results) and any(
        r.status_code == 200 for r in results
    ), [(r.status_code, r.text) for r in results]
    rows = db_rows(
        "billing",
        "select creator_id, amount, status, idempotency_key from payout_ledger where creator_id = %s",
        (creator.user_id,),
    )
    assert len(rows) == 1, rows
    assert (
        str(rows[0]["amount"]) == "100.00"
        and rows[0]["idempotency_key"] == f"tranche:{milestone_id}:1"
    )
    history = billing.get(f"/api/v1/billing/payouts/{creator.user_id}", headers=creator.headers)
    assert history.status_code == 200, history.text
    assert len(history.json()) == 1, history.text


@pytest.mark.journey
def test_client_cannot_tamper_with_what_it_pays_or_gets(client, billing):
    acct = register(client, "tamper")
    other = register(client, "victim")
    path = f"/api/v1/billing/subscribe/{acct.user_id}"
    # an unknown tier never reaches Stripe
    assert billing.post(path, json={"tier": "platinum"}, headers=acct.headers).status_code == 422
    # TVOD is per title, not a subscription
    assert billing.post(path, json={"tier": "tvod"}, headers=acct.headers).status_code == 400
    # price / entitlement fields smuggled into the body are ignored: still a checkout, still no grant
    r = billing.post(
        path,
        json={
            "tier": "svod",
            "price_id": "price_attacker",
            "amount": 1,
            "monthly_price": "0.01",
            "status": "active",
            "is_active": True,
        },
        headers=acct.headers,
    )
    assert r.status_code == 200 and r.json()["status"] == "checkout_required", r.text
    assert _subscription(acct.user_id) is None
    # one user cannot subscribe or cancel for another
    assert (
        billing.post(
            f"/api/v1/billing/subscribe/{other.user_id}",
            json={"tier": "avod"},
            headers=acct.headers,
        ).status_code
        == 403
    )
    assert (
        billing.post(f"/api/v1/billing/cancel/{other.user_id}", headers=acct.headers).status_code
        == 403
    )
    assert _subscription(other.user_id) is None
    # an unsigned / wrongly signed webhook cannot grant SVOD either
    event = _checkout_completed(acct.user_id)
    forged = deliver(billing, event, secret="whsec_not_the_real_secret")
    assert forged.status_code == 400, forged.text
    unsigned = billing.post("/api/v1/billing/webhooks/stripe", json=event)
    assert unsigned.status_code in (400, 422), unsigned.text
    assert _subscription(acct.user_id) is None
    assert _inbox(event["id"]) == []
    # a purchase for someone else's account is refused before any price lookup
    forged_purchase = billing.post(
        "/api/v1/billing/purchase",
        headers=acct.headers,
        json={"user_id": other.user_id, "content_id": str(uuid.uuid4()), "price": "0.01"},
    )
    assert forged_purchase.status_code == 403, forged_purchase.text


@pytest.mark.journey
def test_refund_webhook_marks_invoice_refunded_once(client, billing):
    """invoice.paid -> refund.created (stripe-mock confirms the refund: 100 minor units USD) -> invoice REFUNDED."""
    acct = register(client, "refund")
    stripe_invoice = f"in_e2e_{uuid.uuid4().hex[:14]}"
    paid = stripe_event(
        "invoice.paid",
        {
            "id": stripe_invoice,
            "object": "invoice",
            "total": 100,
            "currency": "usd",
            "lines": {"data": [{"metadata": {"user_id": acct.user_id}}]},
        },
    )
    assert deliver(billing, paid).json()["handled"] is True
    invoice = wait_until(
        lambda: db_row(
            "billing",
            "select id, status, refunded_amount from invoices where stripe_invoice_id = %s",
            (stripe_invoice,),
        ),
        timeout=10,
        desc="invoice row from invoice.paid",
    )
    assert invoice["status"] == "PAID" and str(invoice["refunded_amount"]) == "0.00"

    refund_id = f"re_e2e_{uuid.uuid4().hex[:14]}"
    refund = stripe_event(
        "refund.created",
        {
            "id": refund_id,
            "object": "refund",
            "amount": 100,
            "currency": "usd",
            "charge": "ch_e2e_1",
            "reason": "requested_by_customer",
            "metadata": {"user_id": acct.user_id, "invoice_id": str(invoice["id"])},
        },
    )
    assert deliver(billing, refund).json()["handled"] is True
    row = db_row(
        "billing",
        "select status, amount, invoice_id from refunds where refund_id = %s",
        (refund_id,),
    )
    assert (
        row is not None
        and row["status"] == "PROCESSED"
        and str(row["amount"]) == "1.00"
        and row["invoice_id"] == invoice["id"]
    ), row
    after = db_row(
        "billing", "select status, refunded_amount from invoices where id = %s", (invoice["id"],)
    )
    assert after["status"] == "REFUNDED" and str(after["refunded_amount"]) == "1.00", after
    # the SAME refund redelivered under a NEW event id (Stripe sends refund.created and charge.refunded) is not applied twice
    again = stripe_event("refund.created", refund["data"]["object"])
    assert deliver(billing, again).status_code == 200
    assert len(db_rows("billing", "select 1 from refunds where refund_id = %s", (refund_id,))) == 1
    assert (
        str(
            db_row(
                "billing", "select refunded_amount from invoices where id = %s", (invoice["id"],)
            )["refunded_amount"]
        )
        == "1.00"
    )


@pytest.mark.journey
@pytest.mark.xfail(
    strict=True,
    reason="no entitlement check anywhere in streaming-service (it never asks billing): "
    "premium content plays for a free user. Product gap, see recon q3-e2e-recon.md journey 14",
)
def test_premium_title_needs_an_active_subscription_to_play(client, billing):
    admin = admin_account(client)
    title = create_content(client, admin, is_premium=True)
    published = client.post(
        f"/content/api/v1/content/{title['id']}/publish",
        json={"status": "published"},
        headers=admin.headers,
    )
    assert published.status_code == 200, published.text
    free = register(client, "free")
    session = {"user_id": free.user_id, "content_id": title["id"], "device_id": "e2e-device"}
    denied = client.post("/streaming/api/v1/playback-sessions", json=session, headers=free.headers)
    assert denied.status_code in (
        402,
        403,
    ), f"a free user got {denied.status_code} for premium content: {denied.text[:200]}"
    # ... and the SAME user is let in once SVOD is active
    assert deliver(billing, _checkout_completed(free.user_id)).json()["handled"] is True
    allowed = client.post("/streaming/api/v1/playback-sessions", json=session, headers=free.headers)
    assert allowed.status_code == 201, allowed.text


@pytest.mark.journey
@pytest.mark.xfail(
    strict=True,
    reason="a TVOD purchase cannot be set up through the API: content-service has no way to "
    "set creator_id, so billing refuses every title ('has no creator_id'); no payout_ledger row from a sale",
)
def test_tvod_purchase_checkout_for_a_priced_title(client, billing):
    admin = admin_account(client)
    title = create_content(client, admin, price_usd=3.5)
    buyer = register(client, "buyer")
    r = billing.post(
        "/api/v1/billing/purchase",
        headers=buyer.headers,
        json={"user_id": buyer.user_id, "content_id": title["id"]},
    )
    assert r.status_code == 200 and r.json()["price"] == "3.5", r.text
