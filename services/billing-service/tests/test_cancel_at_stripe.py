"""Cancelling here must stop the billing at Stripe (#1370).

Real PostgreSQL, the real app and services, the real Stripe SDK with only its
HTTP transport faked.
"""

import asyncio
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import stripe
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.billing_routes import get_billing_service
from app.api.webhook_routes import (
    _handle_checkout_session_completed,
    _handle_subscription_deleted,
    _handle_subscription_updated,
)
from app.core.database import get_db
from app.core.metrics import (
    CANCEL_DRIFT,
    CANCELLATION_FAILURES,
    DUPLICATE_SUBSCRIPTIONS,
)
from app.core.reconcile import reconcile_cancellations
from app.main import create_app
from app.models import RevenueTier, Subscription, SubscriptionStatus
from app.repositories import InvoiceRepository, SubscriptionRepository
from tests._auth_tokens import bearer
from tests._fake_stripe import install
from tests.test_stripe_sync_ordering import (  # noqa: F401 - fixtures
    _committed,
    _event,
    _handler_session,
    engine,
    postgres_url,
)

ACTIVE, CANCELLED = SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED
END = 2_000_000_000
END_ISO = "2033-05-18T03:33:20Z"


@pytest.fixture
def fake(monkeypatch):
    return install(monkeypatch)


@pytest.fixture
def factory(engine):  # noqa: F811
    return async_sessionmaker(engine, expire_on_commit=False)


async def _user(factory, sub_id="sub_A", tier=RevenueTier.SVOD, status=ACTIVE):
    user_id = uuid4()
    async with factory() as session:
        row = await SubscriptionRepository(session).create(user_id, tier, Decimal("7.99"))
        row.stripe_subscription_id = sub_id
        row.status = status
        row.is_active = status == ACTIVE
        await session.commit()
    return user_id


async def _post(factory, user_id, path, **kw):
    app = create_app()

    async def _db():
        async with factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = _db
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        method = kw.pop("method", "POST")
        return await client.request(
            method,
            f"/api/v1/billing/{path}/{user_id}",
            headers=bearer(user_id),
            **kw,
        )


def _modifies(fake):
    return [c for c in fake.calls if c[0] == "post"]


async def test_cancel_stops_renewal_and_keeps_access_until_period_end(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    resp = await _post(factory, user_id, "cancel")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "cancellation_pending",
        "tier": "svod",
        "cancel_at_period_end": True,
        "access_ends_at": END_ISO,
    }
    assert fake.subs["sub_A"]["cancel_at_period_end"] is True
    [call] = _modifies(fake)
    assert {k.lower() for k in call[3]} >= {"idempotency-key"}
    row = await _committed(factory, user_id)
    assert (row.status, row.tier, row.is_active) == (ACTIVE, RevenueTier.SVOD, True)
    assert (row.cancel_at_period_end, row.access_ends_at) == (
        True,
        datetime(2033, 5, 18, 3, 33, 20),
    )
    got = await _post(factory, user_id, "subscription", method="GET")
    assert got.json()["cancel_at_period_end"] is True and got.json()["access_ends_at"] == END_ISO


@pytest.mark.parametrize("fault", ["timeout", 500])
async def test_stripe_failure_is_a_502_and_nothing_is_recorded(factory, fake, fault):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    fake.fail, fake.fail_on = fault, ("post",)
    before = CANCELLATION_FAILURES.labels(reason="stripe_error")._value.get()
    resp = await _post(factory, user_id, "cancel")
    assert resp.status_code == 502
    assert "NOT cancelled" in resp.text
    row = await _committed(factory, user_id)
    assert (row.status, row.cancel_at_period_end, row.access_ends_at) == (ACTIVE, False, None)
    assert CANCELLATION_FAILURES.labels(reason="stripe_error")._value.get() == before + 1


async def test_second_cancel_is_idempotent(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    first = await _post(factory, user_id, "cancel")
    second = await _post(factory, user_id, "cancel")
    assert second.status_code == 200 and second.json() == first.json()
    assert len(_modifies(fake)) == 1


async def test_subscription_without_stored_id_is_looked_up(factory, fake):
    user_id = await _user(factory, sub_id=None)
    async with factory() as session:
        await SubscriptionRepository(session).add_customer_id(user_id, f"cus_{user_id}")
        await session.commit()
    fake.add("sub_found", user_id=user_id)
    assert (await _post(factory, user_id, "cancel")).status_code == 200
    assert fake.subs["sub_found"]["cancel_at_period_end"] is True
    assert (await _committed(factory, user_id)).stripe_subscription_id == "sub_found"


async def test_paid_user_with_no_findable_subscription_fails_loudly(factory, fake):
    user_id = await _user(factory, sub_id=None)
    before = CANCELLATION_FAILURES.labels(reason="subscription_not_found")._value.get()
    resp = await _post(factory, user_id, "cancel")
    assert resp.status_code == 502
    row = await _committed(factory, user_id)
    assert (row.status, row.tier, row.cancel_at_period_end) == (ACTIVE, RevenueTier.SVOD, False)
    assert CANCELLATION_FAILURES.labels(reason="subscription_not_found")._value.get() == before + 1


async def test_never_paid_user_has_nothing_to_cancel(factory, fake):
    user_id = await _user(factory, sub_id=None, tier=RevenueTier.AVOD)
    resp = await _post(factory, user_id, "cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "not_subscribed"
    assert not _modifies(fake)


async def test_both_subscriptions_are_cancelled_and_the_longest_decides(factory, fake):
    user_id = await _user(factory, sub_id="sub_A")
    fake.add("sub_A", user_id=user_id, current_period_end=END - 1000)
    fake.add("sub_B", user_id=user_id)
    resp = await _post(factory, user_id, "cancel")
    assert resp.json()["access_ends_at"] == END_ISO
    assert all(s["cancel_at_period_end"] for s in fake.subs.values())
    assert (await _committed(factory, user_id)).stripe_subscription_id == "sub_B"


async def test_one_of_two_failing_is_not_recorded(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    fake.add("sub_B", user_id=user_id)
    fake.fail, fake.fail_on, fake.fail_ids = 500, ("post",), {"sub_B"}
    assert (await _post(factory, user_id, "cancel")).status_code == 502
    assert (await _committed(factory, user_id)).cancel_at_period_end is False


async def test_only_the_deleted_event_ends_access(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    await _post(factory, user_id, "cancel")
    obj = {"id": "sub_A", "status": "active", "metadata": {"user_id": str(user_id)}}
    for handler, kind in (
        (_handle_subscription_updated, "customer.subscription.updated"),
        (_handle_subscription_deleted, "customer.subscription.deleted"),
    ):
        if handler is _handle_subscription_deleted:
            fake.subs["sub_A"]["status"] = "canceled"
        session, svc = await _handler_session(factory)
        async with session:
            await handler(_event(kind, obj, 100), svc)
            await session.commit()
        row = await _committed(factory, user_id)
        if handler is _handle_subscription_updated:
            assert (row.status, row.cancel_at_period_end) == (ACTIVE, True)
    assert (row.status, row.tier, row.cancel_at_period_end, row.access_ends_at) == (
        CANCELLED,
        RevenueTier.AVOD,
        False,
        None,
    )


async def test_choosing_avod_cancels_at_stripe(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    resp = await _post(factory, user_id, "subscribe", json={"tier": "avod"})
    assert resp.json()["status"] == "cancellation_pending"
    assert fake.subs["sub_A"]["cancel_at_period_end"] is True
    assert (await _committed(factory, user_id)).tier == RevenueTier.SVOD


async def test_subscribing_again_before_the_end_resumes_instead_of_charging_twice(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    await _post(factory, user_id, "cancel")
    resp = await _post(factory, user_id, "subscribe", json={"tier": "svod"})
    assert resp.json()["status"] == "resumed"
    assert fake.subs["sub_A"]["cancel_at_period_end"] is False
    assert not [c for c in fake.calls if c[0] == "post" and "checkout" in c[1]]
    row = await _committed(factory, user_id)
    assert (row.cancel_at_period_end, row.access_ends_at) == (False, None)


async def test_failed_resume_is_a_502_and_stays_pending(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    await _post(factory, user_id, "cancel")
    fake.fail, fake.fail_on = 500, ("post",)
    resp = await _post(factory, user_id, "subscribe", json={"tier": "svod"})
    assert resp.status_code == 502 and "NOT resumed" in resp.text
    assert (await _committed(factory, user_id)).cancel_at_period_end is True


async def test_reconciliation_reports_cancelled_here_still_billing_there(factory, fake):
    charged = await _user(factory, sub_id="sub_A", status=CANCELLED)
    stopped = await _user(factory, sub_id="sub_B", status=CANCELLED)
    lost = await _user(factory, sub_id=None, status=CANCELLED)
    await _set(factory, charged, legacy_cancel_suspect=True)
    await _set(factory, lost, legacy_cancel_suspect=True)
    fake.add("sub_A", user_id=charged)
    fake.add("sub_B", status="canceled", user_id=stopped)
    async with factory() as session:
        counts = await reconcile_cancellations(session)
    assert counts == {
        "still_billing": 1,
        "unverifiable": 1,
        "check_failed": 0,
        "duplicate": 0,
        "unmatched": 0,
        "duplicates": {},
        "repaired": 1,  # charged, so given access
    }
    assert CANCEL_DRIFT.labels(state="still_billing")._value.get() == 1
    assert not _modifies(fake)


async def test_cancel_of_an_unknown_user_is_404(factory, fake):
    assert (await _post(factory, uuid4(), "cancel")).status_code == 404
    assert Subscription.__table__.c.cancel_at_period_end.nullable is False


# --- A second checkout while already paying would charge the card twice ---


def _creates(fake):
    return [c for c in fake.calls if c[0] == "post" and c[1] == "/v1/checkout/sessions"]


async def _checkout(factory, user_id):
    return await _post(factory, user_id, "subscribe", json={"tier": "svod"})


async def test_paid_user_cannot_open_a_checkout(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    assert (await _checkout(factory, user_id)).status_code == 409
    assert not _creates(fake)


async def test_paid_at_stripe_before_the_webhook_is_refused(factory, fake):
    user_id = uuid4()
    first = await _checkout(factory, user_id)
    session = fake.sessions[first.json()["checkout_url"].rsplit("/", 1)[1]]
    fake.add("sub_new")  # no metadata: only the completed session shows it
    session.update(status="complete", subscription="sub_new")
    assert (await _checkout(factory, user_id)).status_code == 409
    assert len(_creates(fake)) == 1


async def test_two_tabs_get_one_checkout_session(factory, fake):
    user_id = uuid4()
    first, second = await asyncio.gather(_checkout(factory, user_id), _checkout(factory, user_id))
    third = await _checkout(factory, user_id)
    urls = {r.json()["checkout_url"] for r in (first, second, third)}
    assert len(urls) == 1 and len(fake.sessions) == 1


async def test_expired_session_or_ended_subscription_allows_a_new_one(factory, fake):
    user_id = uuid4()
    await _checkout(factory, user_id)
    fake.sessions["cs_1"]["status"] = "expired"
    assert (await _checkout(factory, user_id)).json()["checkout_url"].endswith("cs_2")
    fake.add("sub_old", status="canceled")
    fake.sessions["cs_2"].update(status="complete", subscription="sub_old")
    assert (await _checkout(factory, user_id)).json()["checkout_url"].endswith("cs_3")


async def test_second_subscription_is_alerted_and_listed_not_refunded(factory, fake, caplog):
    user_id = await _user(factory, sub_id="sub_A")
    fake.add("sub_A", user_id=user_id)
    fake.add("sub_B", user_id=user_id)
    before = DUPLICATE_SUBSCRIPTIONS._value.get()
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_checkout_session_completed(
            _event(
                "checkout.session.completed",
                {
                    "id": "cs_b",
                    "subscription": "sub_B",
                    "metadata": {"user_id": str(user_id), "tier": "svod"},
                },
                1,
            ),
            svc,
        )
        await session.commit()
    assert DUPLICATE_SUBSCRIPTIONS._value.get() == before + 1
    assert "ALERT user" in caplog.text
    async with factory() as session:
        result = await reconcile_cancellations(session)
    assert result["duplicate"] == 1
    assert result["duplicates"] == {str(user_id): ["sub_A", "sub_B"]}
    assert not _modifies(fake)


# --- Lost webhooks, lost answers, and no lock or transaction across Stripe ---


async def _set(factory, user_id, **values):
    async with factory() as session:
        row = await SubscriptionRepository(session).get_by_user(user_id)
        for key, value in values.items():
            setattr(row, key, value)
        await session.commit()


async def _reconcile(factory):
    async with factory() as session:
        return await reconcile_cancellations(session)


async def test_access_ends_at_the_period_end_even_without_the_deleted_event(factory, fake):
    user_id = await _user(factory)
    await _set(factory, user_id, cancel_at_period_end=True, access_ends_at=datetime(2020, 1, 1))
    got = await _post(factory, user_id, "subscription", method="GET")
    assert (got.json()["is_active"], got.json()["tier"]) == (False, "avod")
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_reconciliation_ends_access_stripe_says_is_over(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", status="canceled", user_id=user_id)
    assert (await _reconcile(factory))["repaired"] == 1
    row = await _committed(factory, user_id)
    assert (row.status, row.tier, row.is_active) == (CANCELLED, RevenueTier.AVOD, False)


async def test_reconciliation_leaves_access_when_stripe_does_not_know_the_id(factory, fake):
    user_id = await _user(factory)
    result = await _reconcile(factory)
    assert (result["repaired"], result["unverifiable"]) == (0, 1)
    assert (await _committed(factory, user_id)).status == ACTIVE


async def test_timeout_after_stripe_accepted_is_corrected_by_reconciliation(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)

    def accept_then_time_out(method, path):
        if method == "post":
            fake.subs["sub_A"]["cancel_at_period_end"] = True
            raise stripe.error.APIConnectionError("timed out", should_retry=False)

    fake.on_request = accept_then_time_out
    assert (await _post(factory, user_id, "cancel")).status_code == 502
    fake.on_request = None
    assert (await _reconcile(factory))["repaired"] == 1
    row = await _committed(factory, user_id)
    assert (row.cancel_at_period_end, row.access_ends_at) == (
        True,
        datetime(2033, 5, 18, 3, 33, 20),
    )


async def test_updated_event_carries_a_dashboard_cancellation(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id, cancel_at_period_end=True)
    session, svc = await _handler_session(factory)
    obj = {
        "id": "sub_A",
        "status": "active",
        "cancel_at_period_end": True,
        "current_period_end": END,
        "metadata": {"user_id": str(user_id)},
    }
    async with session:
        await _handle_subscription_updated(_event("customer.subscription.updated", obj, 9), svc)
        await session.commit()
    assert (await _committed(factory, user_id)).cancel_at_period_end is True


async def test_stripe_search_is_never_used(factory, fake):
    user_id = uuid4()
    await _checkout(factory, user_id)
    await _post(factory, user_id, "cancel")
    assert not [c for c in fake.calls if "search" in c[1]]
    assert any(c[1] == "/v1/customers" for c in fake.calls)


def _watch_database(factory, fake):
    """Before answering, record whether any connection holds a transaction or row lock."""
    loop = asyncio.get_running_loop()
    seen: list[tuple[int, int]] = []

    async def look():
        async with factory() as other:
            busy = await other.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND state = 'idle in transaction' AND pid <> pg_backend_pid()"
                )
            )
            rows = (
                await other.execute(select(Subscription).with_for_update(skip_locked=True))
            ).all()
            total = await other.scalar(select(func.count()).select_from(Subscription))
            seen.append((busy, total - len(rows)))

    fake.on_request = lambda m, p: asyncio.run_coroutine_threadsafe(look(), loop).result(10)
    return seen


async def test_cancel_and_checkout_hold_no_transaction_across_stripe(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    seen = _watch_database(factory, fake)
    assert (await _post(factory, user_id, "cancel")).status_code == 200
    await _checkout(factory, uuid4())
    assert seen and set(seen) == {(0, 0)}


async def test_duplicate_check_holds_no_row_lock(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    fake.add("sub_B", user_id=user_id)
    seen = _watch_database(factory, fake)
    session, svc = await _handler_session(factory)
    obj = {
        "id": "cs_b",
        "subscription": "sub_B",
        "customer": f"cus_{user_id}",
        "metadata": {"user_id": str(user_id), "tier": "svod"},
    }
    async with session:
        await _handle_checkout_session_completed(_event("checkout.session.completed", obj, 1), svc)
        await session.commit()
    assert seen and {locked for _, locked in seen} == {0}


def test_alert_counts_the_first_failure_and_ignores_unverifiable():
    reasons = {s.labels["reason"] for s in CANCELLATION_FAILURES.collect()[0].samples}
    assert {"stripe_error", "subscription_not_found"} <= reasons
    rules = Path(__file__).parents[3] / "infrastructure/prometheus/rules/wildframe-alerts.yml"
    assert 'billing_stripe_cancel_drift{state!="unverifiable"}' in rules.read_text()


async def test_checkout_keeps_the_billing_name_and_address_on_the_customer(factory, fake):
    user_id = uuid4()
    await _checkout(factory, user_id)
    sent = next(c[2] for c in fake.calls if c[:2] == ("post", "/v1/checkout/sessions"))
    assert sent["billing_address_collection"] == "required"
    assert (sent["customer_update[address]"], sent["customer_update[name]"]) == ("auto", "auto")
    assert sent["customer"] == f"cus_{user_id}"


# --- Two subscriptions, one of them cancelled by support ---


async def _two_subscriptions(factory, fake):
    user_id = await _user(factory, sub_id="sub_B")
    fake.add("sub_A", user_id=user_id)
    fake.add("sub_B", status="canceled", user_id=user_id)
    return user_id


async def _paid_on(factory, user_id, sub_id):
    row = await _committed(factory, user_id)
    assert (row.status, row.tier, row.is_active) == (ACTIVE, RevenueTier.SVOD, True)
    assert row.stripe_subscription_id == sub_id
    return row


async def _deleted(factory, user_id, sub_id):
    session, svc = await _handler_session(factory)
    obj = {"id": sub_id, "status": "canceled", "metadata": {"user_id": str(user_id)}}
    async with session:
        await _handle_subscription_deleted(_event("customer.subscription.deleted", obj, 9), svc)
        await session.commit()


async def test_cancelling_the_newer_duplicate_keeps_access_on_the_older(factory, fake):
    user_id = await _two_subscriptions(factory, fake)
    await _deleted(factory, user_id, "sub_B")
    await _paid_on(factory, user_id, "sub_A")


@pytest.mark.parametrize("revoked_first", [False, True])
async def test_reconciliation_moves_to_the_charging_subscription(factory, fake, revoked_first):
    user_id = await _two_subscriptions(factory, fake)
    past = datetime(2020, 1, 1)
    await _set(factory, user_id, cancel_at_period_end=True, access_ends_at=past)
    if revoked_first:
        await _post(factory, user_id, "subscription", method="GET")
    result = await _reconcile(factory)
    assert (result["repaired"], result["still_billing"]) == (1, 0)
    row = await _paid_on(factory, user_id, "sub_A")
    assert (row.cancel_at_period_end, row.access_ends_at) == (False, None)
    assert (await _post(factory, user_id, "subscription", method="GET")).json()["is_active"]


async def test_reconciliation_does_not_move_to_a_subscription_recorded_ended(factory, fake):
    user_id = await _two_subscriptions(factory, fake)
    async with factory() as session:
        await SubscriptionRepository(session).save_stripe_state("sub_A", None, True)
        await session.commit()
    await _reconcile(factory)
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_reconciliation_ends_access_for_an_unpaid_subscription(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", status="unpaid", user_id=user_id)
    assert (await _reconcile(factory))["repaired"] == 1
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_cancel_finds_the_customer_through_a_recorded_invoice(factory, fake):
    user_id = await _user(factory, sub_id=None)
    fake.add("sub_old", user_id=user_id)
    async with factory() as session:
        inv = await InvoiceRepository(session).create(
            user_id=user_id,
            amount=Decimal("9.99"),
            currency="USD",
            subscription_id=None,
            stripe_invoice_id=f"in_{user_id.hex}",
        )
        assert inv
        await session.commit()
    fake.invoices[f"in_{user_id.hex}"] = f"cus_{user_id}"
    assert (await _post(factory, user_id, "cancel")).status_code == 200
    assert fake.subs["sub_old"]["cancel_at_period_end"] is True


# Access follows all of the customer's subscriptions, whatever the order (#1373).

STATUSES = [
    "active",
    "trialing",
    "past_due",
    "unpaid",
    "canceled",
    "incomplete",
    "incomplete_expired",
    "paused",
]
PAID = {"active", "trialing"}


async def _event_for(factory, user_id, fake, sub_id, created):
    remote = fake.subs[sub_id]
    deleted = remote["status"] == "canceled"
    handler = _handle_subscription_deleted if deleted else _handle_subscription_updated
    kind = f"customer.subscription.{'deleted' if deleted else 'updated'}"
    session, svc = await _handler_session(factory)
    async with session:
        await handler(_event(kind, dict(remote), created), svc)
        await session.commit()


async def _pair(factory, fake, name, a, b, status=ACTIVE):
    """A user whose row is on subscription A, with A and B at Stripe in these states."""
    ids = (f"sub_A_{name}", f"sub_B_{name}")
    tier = RevenueTier.SVOD if status == ACTIVE else RevenueTier.AVOD
    user_id = await _user(factory, sub_id=ids[0], tier=tier, status=status)
    for sub_id, state in zip(ids, (a, b)):
        fake.add(sub_id, status=state, user_id=user_id)
    return user_id, ids


async def _assert_access(factory, fake, user_id, expected, case):
    row = await _committed(factory, user_id)
    if not expected:
        assert (row.status, row.tier, row.is_active) == (CANCELLED, RevenueTier.AVOD, False), case
        return
    assert (row.status, row.tier, row.is_active) == (ACTIVE, RevenueTier.SVOD, True), case
    assert fake.subs[row.stripe_subscription_id]["status"] in PAID | {"past_due"}, case


@pytest.mark.parametrize("b", STATUSES)
@pytest.mark.parametrize("a", STATUSES)
async def test_access_for_every_pair_of_statuses(factory, fake, a, b):
    keeps = bool({a, b} & (PAID | {"past_due"}))
    for order in ((0, 1), (1, 0)):
        user_id, ids = await _pair(factory, fake, f"e{order[0]}", a, b)
        for n, index in enumerate(order):
            await _event_for(factory, user_id, fake, ids[index], 1000 + n)
        await _assert_access(factory, fake, user_id, keeps, f"events {order}")

    # No event arrived: the row still grants, or was wrongly revoked.
    stale, _ = await _pair(factory, fake, "stale", a, b)
    revoked, _ = await _pair(factory, fake, "revoked", a, b, status=CANCELLED)
    await _reconcile(factory)
    await _assert_access(factory, fake, stale, keeps, "stale grant")
    await _assert_access(factory, fake, revoked, bool({a, b} & PAID), "revoked")


@pytest.mark.parametrize("b", STATUSES)
@pytest.mark.parametrize("a", STATUSES)
async def test_cancelled_user_ends_with_the_paid_period(factory, fake, a, b):
    """Every subscription pending cancellation and the period over: no access."""
    for status, name in ((ACTIVE, "on"), (CANCELLED, "off")):
        user_id, ids = await _pair(factory, fake, name, a, b, status=status)
        for sub_id in ids:
            fake.subs[sub_id].update(cancel_at_period_end=True, current_period_end=1000)
        await _event_for(factory, user_id, fake, ids[0], 1000)
        await _event_for(factory, user_id, fake, ids[1], 1001)
        await _reconcile(factory)
        await _assert_access(factory, fake, user_id, False, name)


async def test_cancel_after_a_duplicate_went_unpaid_stops_every_charge(factory, fake):
    user_id, ids = await _pair(factory, fake, "x", "unpaid", "active")
    await _event_for(factory, user_id, fake, ids[0], 1000)
    assert (await _committed(factory, user_id)).stripe_subscription_id == ids[1]
    assert (await _post(factory, user_id, "cancel")).status_code == 200
    # The failing one ends at once; the paid one at its period end.
    assert fake.subs[ids[0]]["status"] == "canceled"
    assert fake.subs[ids[1]]["cancel_at_period_end"]


async def test_account_deletion_stops_the_renewal_that_falls_in_the_waiting_period(factory, fake):
    user_id = await _user(factory)
    in_five_days = int(time.time()) + 5 * 86400
    fake.add("sub_A", user_id=user_id, current_period_end=in_five_days)
    async with factory() as session:
        service = await get_billing_service(session)
        session_url = await service.start_checkout(uuid4(), "svod")
        await service.sub_repo.save_pending_checkout(user_id, session_url.rsplit("/", 1)[1], 0)
        await session.commit()
        await service.stop_renewal(user_id)
        await session.commit()
    # no charge in five days, the paid days stay
    assert fake.subs["sub_A"]["cancel_at_period_end"] is True
    assert fake.subs["sub_A"]["status"] == "active"
    assert [s["status"] for s in fake.sessions.values()] == ["expired"]


async def test_the_final_deletion_ends_the_subscription_at_once(factory, fake):
    user_id = await _user(factory)
    fake.add("sub_A", user_id=user_id)
    for _ in range(2):  # repeated until it is recorded
        async with factory() as session:
            await (await get_billing_service(session)).end_subscriptions(user_id)
            await session.commit()
    assert fake.subs["sub_A"]["status"] == "canceled"
    async with factory() as session:
        row = await SubscriptionRepository(session).get_by_user(user_id)
    assert row.status == CANCELLED and not row.is_active
