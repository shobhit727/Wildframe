"""Local access follows Stripe, whatever was lost, late or cancelled here only (#1373).

Real PostgreSQL, the real handlers and SDK, Stripe faked at the HTTP boundary.
"""

# ruff: noqa: F811 - pytest fixtures are imported
import asyncio
import logging
import os
from datetime import datetime
from decimal import Decimal

import pytest
from uuid import uuid4
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import webhook_routes as wr
from app.core.database import get_db
from app.main import create_app
from app.models import RevenueTier, SubscriptionStatus
from app.repositories import InvoiceRepository, SubscriptionRepository
from tests.test_migrations import SERVICE_DIR, _ok, mc
from tests.test_cancel_at_stripe import (  # noqa: F401 - fixtures
    _handle_checkout_session_completed,
    _event_for,
    _pair,
    _post,
    _reconcile,
    _set,
    _user,
    factory,
    fake,
)
from tests.test_stripe_sync_ordering import (  # noqa: F401 - fixtures
    _committed,
    _event,
    _handler_session,
    engine,
    postgres_url,
)

ACTIVE, CANCELLED = SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED
CT = "customer.subscription."


async def _customer(factory, u, c):
    async with factory() as s:
        await SubscriptionRepository(s).add_customer_id(u, c)
        await s.commit()


async def test_p1_unpaid_then_paid_event_lost_reconciler_restores(factory, fake):
    """New customer, nothing legacy."""
    u = await _user(factory)
    fake.add("sub_A", status="unpaid", user_id=u)
    await _event_for(factory, u, fake, "sub_A", 1000)
    assert (await _committed(factory, u)).status == CANCELLED
    fake.subs["sub_A"]["status"] = "active"  # paid; event lost
    r = await _reconcile(factory)
    print(r)
    got = (await _post(factory, u, "subscription", method="GET")).json()
    print(got)
    assert got["is_active"]


async def test_p1b_outage_drops_the_event_through_http(factory, fake, monkeypatch):
    """Stripe API down for 3 deliveries: 4th delivery answered 200, never applied."""
    u = await _user(factory, status=CANCELLED, tier=RevenueTier.AVOD)
    s = fake.add("sub_A", user_id=u)
    ev = _event(CT + "updated", dict(s), 1000)
    ev["id"] = "evt_1"
    ev["type"] = CT + "updated"
    monkeypatch.setattr(wr.StripeClient, "handle_webhook", staticmethod(lambda p, h: ev))
    app = create_app()

    async def _db():
        async with factory() as x:
            yield x
            await x.commit()

    app.dependency_overrides[get_db] = _db
    codes = []
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as c:
        path = "/api/v1/billing/webhooks/stripe"
        fake.fail = "timeout"
        for _ in range(3):
            codes.append((await c.post(path, content=b"{}")).status_code)
        fake.fail = None
        codes.append((await c.post(path, content=b"{}")).status_code)
    r = await _reconcile(factory)
    print(codes, r)
    assert (await _committed(factory, u)).is_active


async def test_p1c_resumed_at_stripe_event_late(factory, fake):
    """Cancel pending, renewed at Stripe, event lost, page read after old period end."""
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _set(factory, u, cancel_at_period_end=True, access_ends_at=datetime(2020, 1, 1))
    await _post(factory, u, "subscription", method="GET")
    r = await _reconcile(factory)
    print(r)
    assert (await _committed(factory, u)).is_active


async def test_p2_legacy_local_cancel_stays_findable_after_renewal(factory, fake):
    u = await _user(factory, status=CANCELLED, tier=RevenueTier.AVOD)
    await _set(factory, u, cancelled_at=datetime(2026, 12, 1), legacy_cancel_suspect=True)
    s = fake.add("sub_A", user_id=u)
    before = await _reconcile(factory)
    await _event_for(factory, u, fake, "sub_A", 1000)  # renewal
    after = await _reconcile(factory)
    row = await _committed(factory, u)
    print(before, after, row.status, row.cancelled_at, s["cancel_at_period_end"])
    assert before["still_billing"] == 1
    assert after["still_billing"] == 1 and row.is_active and row.cancelled_at
    assert (await _post(factory, u, "subscription", method="GET")).json()["billed_after_cancel"]
    s["cancel_at_period_end"] = True  # resolved at Stripe
    assert (await _reconcile(factory))["still_billing"] == 0
    assert not (await _committed(factory, u)).legacy_cancel_suspect


async def test_p3_legacy_without_id_is_named(factory, fake, caplog):
    u = await _user(factory, sub_id=None, status=CANCELLED, tier=RevenueTier.AVOD)
    fake.add("sub_old", user_id=u)
    await _set(factory, u, legacy_cancel_suspect=True)
    async with factory() as s:
        await InvoiceRepository(s).create(
            user_id=u,
            amount=Decimal("7.99"),
            currency="USD",
            subscription_id=None,
            stripe_invoice_id=f"in_{u.hex}",
        )
        await s.commit()
    fake.invoices[f"in_{u.hex}"] = f"cus_{u}"
    with caplog.at_level(logging.INFO):
        r = await _reconcile(factory)
    print(r, caplog.text)
    assert r["still_billing"] == 1 or str(u) in caplog.text


async def test_p4_paid_checkout_event_lost_reconciler_grants(factory, fake):
    """Free row, customer stored by start_checkout, subscription paid, webhooks lost."""
    u = await _user(factory, sub_id=None, tier=RevenueTier.AVOD)
    await _customer(factory, u, f"cus_{u}")
    fake.add("sub_N", user_id=u)
    r = await _reconcile(factory)
    print(r)
    again = await _post(factory, u, "subscribe", json={"tier": "svod"})
    print(again.status_code, again.text)
    assert (await _committed(factory, u)).tier == RevenueTier.SVOD or r["still_billing"]


@pytest.mark.parametrize("first,then", [("unpaid", "active"), ("active", "unpaid")])
async def test_p5_stale_answer_cannot_overwrite_a_newer_one(factory, fake, first, then):
    """Stripe changes, and its event arrives, while an older read is in flight."""
    u = await _user(factory)
    fake.add("sub_A", status=first, user_id=u)
    loop = asyncio.get_running_loop()
    late = []

    def during(method, path):
        fake.on_request = None
        fake.subs["sub_A"]["status"] = then
        late.append(
            asyncio.run_coroutine_threadsafe(_event_for(factory, u, fake, "sub_A", 2000), loop)
        )
        try:
            late[0].result(timeout=1)
        except TimeoutError:
            pass  # waiting for the first one's lock

    fake.on_request = during
    await _event_for(factory, u, fake, "sub_A", 1000)
    await asyncio.wrap_future(late[0])
    assert (await _committed(factory, u)).is_active == (then == "active")


async def test_p6_legacy_double_payer_cancel(factory, fake):
    """Before #1373 every checkout made its own Stripe customer. Row on B; A never re-seen."""
    u = await _user(factory, sub_id="sub_B")
    fake.add("sub_A", user_id=u, customer="cus_1")
    fake.add("sub_B", user_id=u, customer="cus_2")
    async with factory() as x:
        for n, c in (("A", "cus_1"), ("B", "cus_2")):
            await InvoiceRepository(x).create(
                user_id=u,
                amount=Decimal("7.99"),
                currency="USD",
                subscription_id=None,
                stripe_invoice_id=f"in_{n}{u.hex}",
            )
            fake.invoices[f"in_{n}{u.hex}"] = c
        await x.commit()
    resp = await _post(factory, u, "cancel")
    r = await _reconcile(factory)
    print(resp.json(), r, {k: v["cancel_at_period_end"] for k, v in fake.subs.items()})
    assert fake.subs["sub_A"]["cancel_at_period_end"]


async def test_p7_cancelled_row_cancels_at_stripe(factory, fake):
    """Legacy user presses cancel again: Stripe stops, and paid time is given back."""
    u = await _user(factory, status=CANCELLED, tier=RevenueTier.AVOD)
    fake.add("sub_A", user_id=u)
    resp = await _post(factory, u, "cancel")
    print(resp.json())
    assert fake.subs["sub_A"]["cancel_at_period_end"]
    r = await _reconcile(factory)
    row = await _committed(factory, u)
    print(r, row.is_active, row.cancel_at_period_end)
    assert row.is_active and row.cancel_at_period_end


async def test_p8_late_checkout_keeps_pending(factory, fake, monkeypatch):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _post(factory, u, "cancel")
    monkeypatch.setattr(
        wr.StripeClient, "retrieve_subscription", staticmethod(lambda i: dict(fake.subs[i]))
    )
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_checkout_session_completed(
            _event(
                "checkout.session.completed",
                {
                    "id": "cs",
                    "metadata": {"user_id": str(u), "tier": "svod"},
                    "subscription": "sub_A",
                    "customer": f"cus_{u}",
                },
                1,
            ),
            svc,
        )
        await session.commit()
    assert (await _committed(factory, u)).cancel_at_period_end


async def test_p9_webhook_vs_reconciler_concurrent(factory, fake):
    """Many rounds of both at once: no deadlock, result follows Stripe."""
    for n in range(25):
        u, ids = await _pair(factory, fake, f"r{n}", "active", "active")
        fake.subs[ids[0]]["status"] = "canceled"
        out = await asyncio.gather(
            _event_for(factory, u, fake, ids[0], 1000),
            _event_for(factory, u, fake, ids[1], 1000),
            _reconcile(factory),
            _reconcile(factory),
            return_exceptions=True,
        )
        assert not [o for o in out if isinstance(o, Exception)], out
        row = await _committed(factory, u)
        assert row.is_active and row.stripe_subscription_id == ids[1], n


async def test_p10_checkout_and_updated_lock_order(factory, fake, monkeypatch):
    """Customer not stored yet; both events of one new subscription at once."""
    u = await _user(factory, sub_id=None, tier=RevenueTier.AVOD)
    fake.add("sub_A", user_id=u)
    monkeypatch.setattr(
        wr.StripeClient, "retrieve_subscription", staticmethod(lambda i: dict(fake.subs[i]))
    )
    session, svc = await _handler_session(factory)
    inserted = asyncio.Event()
    go = asyncio.Event()
    real = svc.sub_repo.add_customer_id

    async def slow(*a):
        await real(*a)
        inserted.set()
        await go.wait()

    svc.sub_repo.add_customer_id = slow

    async def checkout():
        async with session:
            await _handle_checkout_session_completed(
                _event(
                    "checkout.session.completed",
                    {
                        "id": "cs",
                        "metadata": {"user_id": str(u), "tier": "svod"},
                        "subscription": "sub_A",
                        "customer": f"cus_{u}",
                    },
                    1,
                ),
                svc,
            )
            await session.commit()

    t1 = asyncio.create_task(checkout())
    await inserted.wait()
    t2 = asyncio.create_task(_event_for(factory, u, fake, "sub_A", 1000))
    await asyncio.sleep(1)
    go.set()
    out = await asyncio.gather(t1, t2, return_exceptions=True)
    assert not [
        type(getattr(o, "orig", o)).__name__ + str(o)[:120] for o in out if isinstance(o, Exception)
    ]


# Payers the database does not know about.


async def test_payer_without_a_row_is_granted_or_reported(factory, fake, caplog):
    known = uuid4()
    fake.add("sub_known", user_id=known)
    by_session = uuid4()
    fake.add("sub_session", customer="cus_s")
    fake.sessions["cs_s"] = {
        "id": "cs_s",
        "subscription": "sub_session",
        "client_reference_id": str(by_session),
    }
    by_customer = uuid4()
    fake.add("sub_customer", customer="cus_c")
    fake.customers["cus_c"] = {"user_id": str(by_customer)}
    fake.add("sub_nobody", customer="cus_nobody", metadata={"user_id": "someone"})
    fake.add("sub_gone", status="canceled", user_id=uuid4())
    fake.page = 2
    r = await _reconcile(factory)
    for u in (known, by_session, by_customer):
        assert (await _committed(factory, u)).is_active
    assert r["unmatched"] == 1 and "cus_nobody" in caplog.text
    lists = [c for c in fake.calls if c[1] == "/v1/subscriptions" and "customer" not in c[2]]
    assert len(lists) == 2  # paged


async def test_ended_subscriber_costs_no_stripe_call(factory, fake):
    u = await _user(factory, status=CANCELLED, tier=RevenueTier.AVOD)
    fake.add("sub_A", status="canceled", user_id=u)
    await _reconcile(factory)
    assert [c[1] for c in fake.calls] == ["/v1/subscriptions"]


async def test_legacy_payer_without_invoice_is_still_found(factory, fake):
    """A second customer nobody stored: the listing finds it."""
    u = await _user(factory, sub_id="sub_B")
    fake.add("sub_A", user_id=u, customer="cus_1")
    fake.add("sub_B", user_id=u, customer="cus_2")
    r = await _reconcile(factory)
    assert r["duplicate"] == 1
    async with factory() as s:
        assert set(await SubscriptionRepository(s).get_customer_ids(u)) == {"cus_1", "cus_2"}


async def test_deleted_customer_does_not_block_its_events(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", status="canceled", user_id=u)
    await _customer(factory, u, "cus_deleted")
    fake.deleted_customers = {"cus_deleted"}
    await _event_for(factory, u, fake, "sub_A", 1000)
    assert not (await _committed(factory, u)).is_active


async def _insert_then_upgrade(scratch, cases, users):
    db = create_async_engine(make_url(scratch).set(drivername="postgresql+asyncpg"))
    try:
        async with db.begin() as conn:
            for name, (status, tier, sub_id, ended, _) in cases.items():
                await conn.execute(
                    text(
                        "INSERT INTO subscriptions (id, user_id, tier, monthly_price,"
                        " currency, status, stripe_subscription_id, started_at, created_at,"
                        " updated_at, is_active) VALUES (:id, :user, :tier, 0, 'USD',"
                        " :status, :sub, now(), now(), now(), true)"
                    ),
                    {
                        "id": uuid4(),
                        "user": users[name],
                        "tier": tier,
                        "status": status,
                        "sub": sub_id,
                    },
                )
                if ended:
                    await conn.execute(
                        text(
                            "INSERT INTO stripe_subscription_states"
                            " (stripe_subscription_id, ended_at) VALUES (:sub, now())"
                        ),
                        {"sub": sub_id},
                    )
        _ok(mc.alembic(SERVICE_DIR, scratch, "upgrade", "head"), "upgrade head")
        async with db.connect() as conn:
            rows = await conn.execute(
                text("SELECT user_id, legacy_cancel_suspect FROM subscriptions")
            )
            marked = dict(rows.all())
    finally:
        await db.dispose()
    return marked


def test_migration_marks_what_may_have_been_cancelled_here_only():
    """Revision 0003 marks cancelled and downgraded rows with no recorded end."""
    url = os.environ["TEST_DATABASE_URL"]
    cases = {  # name: (status, tier, subscription, ended, marked)
        "cancelled": ("CANCELLED", "AVOD", "sub_1", False, True),
        "no_id": ("CANCELLED", "AVOD", None, False, True),
        "downgraded": ("ACTIVE", "AVOD", "sub_2", False, True),
        "ended": ("CANCELLED", "AVOD", "sub_3", True, False),
        "paying": ("ACTIVE", "SVOD", "sub_4", False, False),
        "free": ("ACTIVE", "AVOD", None, False, False),
    }
    with mc.scratch_database(url) as scratch:
        _ok(mc.alembic(SERVICE_DIR, scratch, "upgrade", "0002"), "upgrade 0002")
        marked = asyncio.run(
            _insert_then_upgrade(scratch, cases, users := {n: uuid4() for n in cases})
        )
    assert {n: marked[u] for n, u in users.items()} == {n: c[4] for n, c in cases.items()}
