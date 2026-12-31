# ruff: noqa: F811 - pytest fixtures are imported
"""Slow or failing Stripe, and what cancel, refunds and disputes must do (#1373)."""

import asyncio
import copy
import time
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.webhook_routes import _EVENT_HANDLERS, _handle_subscription_deleted
from app.core import reconcile
from app.core.stripe_client import StripeClient
from app.core.metrics import CANCEL_DRIFT, RECONCILE_LAST_SUCCESS
from app.models import RevenueTier, SubscriptionStatus
from app.repositories import InvoiceRepository, SubscriptionRepository
from tests.test_cancel_at_stripe import (  # noqa: F401 - fixtures
    _event_for,
    _post,
    _reconcile,
    _set,
    _user,
    factory,
    fake,
)
from tests.test_stripe_sync import _customer
from tests.test_stripe_sync_ordering import (  # noqa: F401 - fixtures
    _committed,
    _event,
    _handler_session,
    engine,
    postgres_url,
)

ACTIVE, CANCELLED = SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED
CT = "customer.subscription."
SVOD = {"json": {"tier": "svod"}}
SCHEMA = {}


def _prod(engine, idle="30000", lock="5000", pool_timeout=30):
    """Same pool and timeouts as app/core/database.py, on the test schema."""
    return create_async_engine(
        engine.url,
        pool_size=5,
        max_overflow=5,
        pool_timeout=pool_timeout,
        connect_args={
            "command_timeout": 30,
            "server_settings": {
                "search_path": SCHEMA["s"],
                "statement_timeout": "10000",
                "lock_timeout": lock,
                "idle_in_transaction_session_timeout": idle,
            },
        },
    )


@pytest_asyncio.fixture
async def prod(engine, factory):
    async with engine.connect() as c:
        SCHEMA["s"] = (await c.execute(text("show search_path"))).scalar_one()
    made = []

    def make(**k):
        e = _prod(engine, **k)
        made.append(e)
        return async_sessionmaker(e, expire_on_commit=False)

    yield make
    for e in made:
        await e.dispose()


async def test_q1_slow_stripe_does_not_block_a_paying_users_read(prod, factory, fake):
    """10 events, Stripe answers each call in 2 s. Another payer reads their subscription."""
    f = prod()
    us = []
    for i in range(10):
        u = await _user(factory, sub_id=f"sub_{i}")
        fake.add(f"sub_{i}", user_id=u)
        us.append(u)
    payer = await _user(factory, sub_id="sub_p")
    fake.on_request = lambda m, p: time.sleep(2)
    ts = [asyncio.create_task(_event_for(f, u, fake, f"sub_{i}", 1)) for i, u in enumerate(us)]
    await asyncio.sleep(0.7)
    t = time.monotonic()
    r = await _post(f, payer, "subscription", method="GET")
    dt = time.monotonic() - t
    print("Q1 GET", r.status_code, round(dt, 1), "s")
    fake.on_request = None
    await asyncio.gather(*ts, return_exceptions=True)
    assert dt < 1


async def test_q2_stripe_slow_but_answering_event_is_applied(prod, factory, fake):
    """Scaled 1:20: idle limit 1.5 s for 30 s; each of the 2 calls takes 0.8 s for 16 s."""
    f = prod(idle="1500")
    u = await _user(factory)
    fake.add("sub_A", status="canceled", user_id=u)
    fake.on_request = lambda m, p: time.sleep(0.8)
    try:
        await _event_for(f, u, fake, "sub_A", 1)
    except Exception as e:
        print("Q2", type(e).__name__, str(e)[:160])
    fake.on_request = None
    assert not (await _committed(factory, u)).is_active


async def test_q3_one_locked_user_does_not_stop_reconciliation(prod, factory, fake):
    """A user's lock is held longer than lock_timeout (their event waits for a slow Stripe)."""
    f = prod(lock="500")
    us = []
    for i in range(3):
        u = await _user(factory, sub_id=f"sub_{i}")
        fake.add(f"sub_{i}", status="canceled", user_id=u)
        us.append(u)
    first = sorted(us, key=str)[0]
    async with factory() as s:
        await SubscriptionRepository(s).lock_user(first)
        try:
            counts = await _reconcile(f)
            assert (
                counts["check_failed"] == 1
                and CANCEL_DRIFT.labels(state="check_failed")._value.get() == 1
                and RECONCILE_LAST_SUCCESS._value.get() > 0
            )
        except Exception as e:
            print("Q3 run aborted:", type(e).__name__, str(e)[:110])
    left = [(await _committed(factory, u)).is_active for u in us if u != first]
    print("Q3 others still with access:", left)
    assert not any(left)


async def test_q4_cancel_during_a_slow_sync(prod, factory, fake):
    f = prod(lock="500")
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    slow = iter([1.5])  # only the sync's first request
    fake.on_request = lambda m, p: time.sleep(next(slow, 0))
    event = asyncio.create_task(_event_for(f, u, fake, "sub_A", 1))
    await asyncio.sleep(0.5)
    resp = await _post(f, u, "cancel")
    await event
    assert resp.status_code == 200
    assert (await _committed(factory, u)).cancel_at_period_end


async def test_q5_row_without_id_and_ended_subscription_loses_access(factory, fake):
    u = await _user(factory, sub_id=None)
    await _customer(factory, u, f"cus_{u}")
    fake.add("sub_old", status="canceled", user_id=u)
    r = await _reconcile(factory)
    print("Q5", r)
    assert not (await _committed(factory, u)).is_active


async def test_q6_free_user_marked_by_migration_buys_first_time(factory, fake):
    """Clicked cancel without ever paying before #1373 (row CANCELLED, no id), buys now."""
    u = await _user(factory, sub_id=None, status=CANCELLED, tier=RevenueTier.AVOD)
    await _set(factory, u, legacy_cancel_suspect=True, cancelled_at=datetime(2026, 1, 1))
    await _reconcile(factory)
    fake.add("sub_new", user_id=u, created=int(time.time()))
    await _event_for(factory, u, fake, "sub_new", 5)
    r = await _reconcile(factory)
    g = (await _post(factory, u, "subscription", method="GET")).json()
    print("Q6", r["still_billing"], g)
    assert r["still_billing"] == 0 and not g["billed_after_cancel"]


async def test_q7_cancel_with_second_unstored_customer(factory, fake):
    """No invoice for cus_1. Cancel, then hourly run, then B's period ends."""
    u = await _user(factory, sub_id="sub_B")
    fake.add("sub_A", user_id=u, customer="cus_1")
    fake.add("sub_B", user_id=u, customer="cus_2")
    await _post(factory, u, "cancel")
    await _reconcile(factory)
    fake.subs["sub_B"]["status"] = "canceled"
    await _event_for(factory, u, fake, "sub_B", 9)
    r2 = await _reconcile(factory)
    print("Q7 after", r2)
    assert fake.subs["sub_A"]["cancel_at_period_end"]


async def test_q8_one_unreadable_old_invoice_does_not_block_cancel(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _customer(factory, u, f"cus_{u}")
    async with factory() as s:
        await InvoiceRepository(s).create(
            user_id=u,
            amount=Decimal("7.99"),
            currency="USD",
            subscription_id=None,
            stripe_invoice_id="in_old",
        )
        await s.commit()
    fake.fail, fake.fail_ids = 404, {"/v1/invoices/in_old"}
    r = await _post(factory, u, "cancel")
    print("Q8", r.status_code, r.text)
    assert fake.subs["sub_A"]["cancel_at_period_end"]


async def test_q8b_cancel_cost_after_three_years(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _customer(factory, u, f"cus_{u}")
    async with factory() as s:
        for i in range(36):
            await InvoiceRepository(s).create(
                user_id=u,
                amount=Decimal("7.99"),
                currency="USD",
                subscription_id=None,
                stripe_invoice_id=f"in_{i}",
            )
        await s.commit()
    await _post(factory, u, "cancel")
    print("Q8b calls", len(fake.calls))
    assert len(fake.calls) < 10


async def test_q9_payer_without_row_can_cancel(factory, fake):
    u = uuid4()
    await _customer(factory, u, f"cus_{u}")
    fake.add("sub_A", user_id=u)
    r = await _post(factory, u, "cancel")
    print("Q9", r.status_code, r.text)
    assert fake.subs["sub_A"]["cancel_at_period_end"]


@pytest.mark.parametrize("fault", ["timeout", 429, 500])
async def test_q10_outage_keeps_payers_and_never_grants(factory, fake, fault):
    p = await _user(factory, sub_id="sub_p")
    fake.add("sub_p", user_id=p)
    x = await _user(factory, sub_id="sub_x", status=CANCELLED, tier=RevenueTier.AVOD)
    fake.add("sub_x", status="canceled", user_id=x)
    fake.fail = fault
    for u, s in ((p, "sub_p"), (x, "sub_x")):
        with pytest.raises(Exception):
            await _event_for(factory, u, fake, s, 1)
    r = await _reconcile(factory)
    assert r["check_failed"]
    assert (await _post(factory, p, "subscription", method="GET")).json()["is_active"]
    assert not (await _committed(factory, x)).is_active


async def test_q11_parallel_syncs_with_changing_stripe(factory, fake):
    import random

    rnd = random.Random(1)
    for n in range(15):
        u = await _user(factory, sub_id=f"s{n}")
        fake.add(f"s{n}", user_id=u)

        async def ev(n=n, u=u):
            await asyncio.sleep(rnd.random() / 50)
            fake.subs[f"s{n}"]["status"] = rnd.choice(["active", "unpaid"])
            await _event_for(
                factory,
                u,
                fake,
                f"s{n}",
                rnd.randint(1, 9),
            )

        await asyncio.gather(*[ev() for _ in range(6)], _reconcile(factory))
        assert (await _committed(factory, u)).is_active == (
            fake.subs[f"s{n}"]["status"] == "active"
        )


async def test_q12_cancel_while_a_sync_holds_an_older_answer(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    loop = asyncio.get_running_loop()
    late = []

    def during(m, p):
        fake.on_request = None
        late.append(asyncio.run_coroutine_threadsafe(_post(factory, u, "cancel"), loop))
        time.sleep(0.6)

    # copy answers: a real answer is fixed when sent
    await_ev = _event_for(factory, u, fake, "sub_A", 1)
    fake.on_request = during
    await await_ev
    r = await asyncio.wrap_future(late[0])
    row = await _committed(factory, u)
    assert (
        r.status_code == 200
        and row.cancel_at_period_end
        and fake.subs["sub_A"]["cancel_at_period_end"]
    )


async def test_q13_double_click_checkout_one_session(factory, fake):
    u = await _user(factory, sub_id=None, tier=RevenueTier.AVOD)
    rs = await asyncio.gather(
        *[_post(factory, u, "subscribe", json={"tier": "svod"}) for _ in range(4)]
    )
    print("Q13", [r.status_code for r in rs])
    assert len(fake.sessions) == 1 and {r.status_code for r in rs} == {200}


async def test_q14_deleted_event_for_id_stripe_does_not_know(factory, fake):
    """Was tested before with Stripe answering nothing; the replacement answers 'canceled'."""
    u = await _user(factory)
    s, svc = await _handler_session(factory)
    async with s:
        await _handle_subscription_deleted(
            _event(CT + "deleted", {"id": "sub_A", "metadata": {"user_id": str(u)}}, 9), svc
        )
        await s.commit()
    r = await _reconcile(factory)
    print("Q14", r)
    assert not (await _committed(factory, u)).is_active


async def test_q15_deleted_stripe_customer_can_subscribe_again(factory, fake):
    u = await _user(factory, sub_id=None, status=CANCELLED, tier=RevenueTier.AVOD)
    await _customer(factory, u, "cus_deleted")
    fake.deleted_customers = {"cus_deleted"}
    await _post(factory, u, "subscribe", json={"tier": "svod"})
    used = [
        c[2].get("customer")
        for c in fake.calls
        if c[1] == "/v1/checkout/sessions" and c[0] == "post"
    ]
    print("Q15", used)
    assert used != ["cus_deleted"]


@pytest.mark.parametrize("n,wait", [(1, 30), (4, 30), (8, 30), (10, 30), (20, 3)])
async def test_q1c_pool(prod, factory, fake, n, wait):
    f = prod(pool_timeout=wait)
    us = []
    for i in range(n):
        u = await _user(factory, sub_id=f"sub_{i}")
        fake.add(f"sub_{i}", user_id=u)
        us.append(u)
    payer = await _user(factory, sub_id="sub_p")
    fake.on_request = lambda m, p: time.sleep(2)
    ts = [asyncio.create_task(_event_for(f, u, fake, f"sub_{i}", 1)) for i, u in enumerate(us)]
    await asyncio.sleep(0.7)
    t = time.monotonic()
    try:
        r = (await _post(f, payer, "subscription", method="GET")).status_code
    except Exception as e:
        r = type(e).__name__
    print(
        "Q1C events",
        n,
        "pool_timeout",
        wait,
        "GET",
        r,
        round(time.monotonic() - t, 1),
        "s",
        f.kw["bind"].pool.status(),
    )
    fake.on_request = None
    await asyncio.gather(*ts, return_exceptions=True)


async def test_q7b_same_but_reconciled_before_cancel(factory, fake):
    """Normal order after deploy: the first run stores cus_1, then the user cancels."""
    u = await _user(factory, sub_id="sub_B")
    fake.add("sub_A", user_id=u, customer="cus_1")
    fake.add("sub_B", user_id=u, customer="cus_2")
    await _reconcile(factory)
    await _post(factory, u, "cancel")
    assert all(s["cancel_at_period_end"] for s in fake.subs.values())


@pytest.mark.parametrize("first,then", [("unpaid", "active"), ("active", "unpaid")])
async def test_q16_stale_answer_on_the_last_read(factory, fake, first, then):
    """Like the PR's p5, but Stripe changes after the LAST request (the list), not the first."""
    u = await _user(factory)
    fake.add("sub_A", status=first, user_id=u)
    loop = asyncio.get_running_loop()
    late = []

    def during(m, path):
        if path != "/v1/subscriptions":
            return
        fake.on_request = None
        fake.subs["sub_A"]["status"] = then
        late.append(
            asyncio.run_coroutine_threadsafe(_event_for(factory, u, fake, "sub_A", 2000), loop)
        )
        try:
            late[0].result(timeout=1)
        except TimeoutError:
            pass

    fake.on_request = during
    await _event_for(factory, u, fake, "sub_A", 1000)
    await asyncio.wrap_future(late[0])
    assert (await _committed(factory, u)).is_active == (then == "active")


# A query must hold nothing while Stripe answers (every path that asks it).


async def test_no_connection_is_held_during_any_stripe_call(engine, factory, fake):
    held = []
    fake.on_request = lambda m, path: held.append((path, engine.pool.checkedout()))
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _event_for(factory, u, fake, "sub_A", 1)
    await _post(factory, u, "cancel")
    await _post(factory, u, "subscribe", json={"tier": "svod"})
    fake.subs["sub_A"]["status"] = "canceled"
    await _post(factory, u, "subscribe", json={"tier": "svod"})
    await _reconcile(factory)
    _paid_charge(fake, "sub_A", refunded=True)
    await _deliver(factory, "charge.refunded", fake.charges["ch_1"])
    assert held and [h for h in held if h[1]] == []


async def _deliver(factory, kind, obj):
    session, svc = await _handler_session(factory)
    async with session:
        await _EVENT_HANDLERS[kind](_event(kind, obj, int(time.time())), svc)
        await session.commit()


def _paid_charge(fake, sub_id, **extra):
    fake.invoice_subs["in_1"] = sub_id
    fake.charges["ch_1"] = {"id": "ch_1", "object": "charge", "invoice": "in_1", **extra}


@pytest.mark.parametrize("status", ["past_due", "unpaid"])
async def test_cancel_while_a_payment_fails_ends_at_once_and_stops_retries(factory, fake, status):
    u = await _user(factory)
    fake.add("sub_A", status=status, user_id=u)
    fake.open_invoices["in_open"] = {"subscription": "sub_A", "auto_advance": True}
    resp = await _post(factory, u, "cancel")
    assert resp.json()["status"] == "cancelled"
    assert fake.subs["sub_A"]["status"] == "canceled"
    assert fake.open_invoices["in_open"]["auto_advance"] is False
    assert not (await _committed(factory, u)).is_active


@pytest.mark.parametrize(
    "kind,refunded,ends",
    [
        ("charge.refunded", True, True),
        ("charge.refunded", False, False),
        ("refund.created", True, True),
        ("refund.created", False, False),
    ],
)
async def test_only_a_full_refund_ends_access(factory, fake, kind, refunded, ends):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    _paid_charge(fake, "sub_A", refunded=refunded)
    obj = fake.charges["ch_1"] | {"refunds": {"data": []}}
    if kind == "refund.created":
        obj = {"id": "re_1", "charge": "ch_1", "amount": 799, "currency": "usd"}
    await _deliver(factory, kind, obj)
    assert (fake.subs["sub_A"]["status"] == "canceled") is ends
    assert (await _committed(factory, u)).is_active is not ends


@pytest.mark.parametrize("status,ends", [("lost", True), ("won", False), ("needs_response", False)])
async def test_a_dispute_ends_access_only_when_lost(factory, fake, status, ends):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    _paid_charge(fake, "sub_A")
    await _deliver(factory, "charge.dispute.closed", {"status": status, "charge": "ch_1"})
    assert (await _committed(factory, u)).is_active is not ends


async def test_a_resume_made_at_stripe_is_left_alone(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _post(factory, u, "cancel")
    fake.subs["sub_A"]["cancel_at_period_end"] = False  # support undoes it
    await _event_for(factory, u, fake, "sub_A", 2)
    assert fake.subs["sub_A"]["cancel_at_period_end"] is False


async def test_a_paying_user_keeps_access_when_reconciliation_breaks(factory, fake, monkeypatch):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)

    async def broken(*a, **k):
        raise RuntimeError("connection closed")

    monkeypatch.setattr(reconcile, "sync_access", broken)
    assert (await _reconcile(factory))["check_failed"] == 1
    assert (await _committed(factory, u)).is_active


async def test_the_charge_is_read_back_not_taken_from_the_event(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    _paid_charge(fake, "sub_A", refunded=True)
    await _deliver(factory, "charge.refunded", {"id": "ch_1", "refunds": {"data": []}})
    assert not (await _committed(factory, u)).is_active


async def test_cancel_retried_after_stripe_already_ended_it(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u, status="past_due")
    await _event_for(factory, u, fake, "sub_A", 1)
    await _set(factory, u, status=ACTIVE, tier=RevenueTier.SVOD, stripe_subscription_id="sub_A")
    fake.subs["sub_A"]["status"] = "canceled"  # ended, the answer was lost
    resp = await _post(factory, u, "cancel")
    assert resp.status_code == 200
    assert not (await _committed(factory, u)).is_active


@pytest.mark.parametrize("kind,obj", [("charge.refunded", {"id": "ch_1"}), ("dispute", None)])
async def test_money_back_for_an_earlier_month_keeps_access(factory, fake, kind, obj):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    _paid_charge(fake, "sub_A", refunded=True)
    fake.invoice_ends["in_1"] = int(time.time()) - 60
    if kind == "dispute":
        kind, obj = "charge.dispute.closed", {"status": "lost", "charge": "ch_1"}
    await _deliver(factory, kind, obj | {"refunds": {"data": []}})
    assert fake.subs["sub_A"]["status"] == "active"
    assert fake.subs["sub_A"]["cancel_at_period_end"] is (kind == "charge.dispute.closed")
    assert (await _committed(factory, u)).is_active


@pytest.mark.parametrize(
    "refunded,dispute,old,ends",
    [
        (True, None, False, True),
        (True, None, True, False),
        (False, "lost", True, False),
        (False, None, False, False),
        (False, "lost", False, True),
        (False, "won", False, False),
    ],
)
async def test_reconciliation_applies_the_rule_when_the_event_was_lost(
    factory, fake, refunded, dispute, old, ends
):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _event_for(factory, u, fake, "sub_A", 1)
    _paid_charge(fake, "sub_A", refunded=refunded)
    if old:
        fake.invoice_ends["in_1"] = int(time.time()) - 60
    if dispute:
        fake.disputes = [{"id": "dp_1", "status": dispute, "charge": "ch_1"}]
    else:
        fake.refunds = [{"id": "re_1", "charge": "ch_1", "created": int(time.time())}]
    for _ in range(2):  # a second run finds it done
        counts = await _reconcile(factory)
        assert counts["check_failed"] == 0
        assert (await _committed(factory, u)).is_active is not ends
    assert (fake.subs["sub_A"]["status"] == "canceled") is ends
    stopped = dispute == "lost" and old
    assert fake.subs["sub_A"]["cancel_at_period_end"] is stopped
    actions = await _audited(factory)
    expected = ["action=ended"] if ends else ["action=renewal_stopped"] if stopped else []
    assert actions == expected


@pytest.mark.parametrize("action", ["cancel", "resume"])
async def test_a_read_older_than_our_own_write_is_not_written(factory, fake, monkeypatch, action):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    if action == "resume":
        await _post(factory, u, "cancel")
    loop = asyncio.get_running_loop()
    real = StripeClient.find_subscriptions
    calls = []

    def find(customers, ids):
        answer = copy.deepcopy(real(customers, ids))
        calls.append(1)
        if len(calls) == 1:  # the sync holds its answer while the user acts
            path, body = ("cancel", {}) if action == "cancel" else ("subscribe", SVOD)
            done = asyncio.run_coroutine_threadsafe(_post(factory, u, path, **body), loop)
            assert done.result(timeout=15).status_code == 200
        return answer

    monkeypatch.setattr(StripeClient, "find_subscriptions", staticmethod(find))
    await _event_for(factory, u, fake, "sub_A", 1)
    row = await _committed(factory, u)
    assert row.cancel_at_period_end is (action == "cancel")


async def _audited(factory):
    async with factory() as session:
        rows = await session.execute(text("SELECT details FROM billing_audits"))
        return [details.split()[-1] for (details,) in rows]


async def test_resume_after_a_lost_dispute_of_an_earlier_month_stands(factory, fake):
    u = await _user(factory)
    fake.add("sub_A", user_id=u)
    await _event_for(factory, u, fake, "sub_A", 1)
    _paid_charge(fake, "sub_A")
    fake.invoice_ends["in_1"] = int(time.time()) - 60
    fake.disputes = [{"id": "dp_1", "status": "lost", "charge": "ch_1"}]
    await _deliver(factory, "charge.dispute.closed", {"status": "lost", "charge": "ch_1"})
    assert (await _committed(factory, u)).cancel_at_period_end
    await _post(factory, u, "subscribe", **SVOD)
    await _reconcile(factory)
    await _deliver(factory, "charge.dispute.closed", {"status": "lost", "charge": "ch_1"})
    assert fake.subs["sub_A"]["cancel_at_period_end"] is False
    assert await _audited(factory) == ["action=renewal_stopped"]


@pytest.mark.parametrize("during,stops", [(True, True), (False, False)])
async def test_a_lost_refund_event_is_judged_by_when_it_was_refunded(factory, fake, during, stops):
    u = await _older_month(factory, fake)
    over = fake.invoice_ends["in_1"]  # the period is over by the time of this run
    refunded = over - 60 if during else over + 30
    fake.refunds = [{"id": "re_1", "charge": "ch_1", "created": refunded}]
    await _reconcile(factory)
    assert fake.subs["sub_A"]["status"] == "active"
    assert fake.subs["sub_A"]["cancel_at_period_end"] is stops
    assert (await _committed(factory, u)).is_active


async def _older_month(factory, fake, **extra):
    u = await _user(factory)
    fake.add("sub_A", user_id=u, **extra)
    await _event_for(factory, u, fake, "sub_A", 1)
    _paid_charge(fake, "sub_A", refunded=True)
    fake.invoice_ends["in_1"] = int(time.time()) - 60
    return u


async def test_a_refund_seen_after_the_next_month_was_paid_keeps_it(factory, fake):
    u = await _older_month(factory, fake)
    refunded = fake.invoice_ends["in_1"] - 60
    fake.refunds = [{"id": "re_1", "charge": "ch_1", "created": refunded}]
    await _reconcile(factory)
    row = await _committed(factory, u)
    assert row.is_active and row.cancel_at_period_end
    assert await _audited(factory) == ["action=renewal_stopped"]
    await _post(factory, u, "subscribe", **SVOD)
    for _ in range(2):
        await _reconcile(factory)
    assert fake.subs["sub_A"]["cancel_at_period_end"] is False
    assert await _audited(factory) == ["action=renewal_stopped"]


async def test_resume_stands_after_a_dispute_that_found_it_cancelling(factory, fake):
    u = await _older_month(factory, fake)
    await _post(factory, u, "cancel")
    fake.disputes = [{"id": "dp_1", "status": "lost", "charge": "ch_1"}]
    await _deliver(factory, "charge.dispute.closed", {"status": "lost", "charge": "ch_1"})
    assert await _audited(factory) == ["action=already_stopping"]
    await _post(factory, u, "subscribe", **SVOD)
    for _ in range(2):
        await _reconcile(factory)
    assert fake.subs["sub_A"]["cancel_at_period_end"] is False


async def test_a_failing_one_disputed_later_is_recorded_as_ended(factory, fake):
    await _older_month(factory, fake, status="past_due")
    await _deliver(factory, "charge.dispute.closed", {"status": "lost", "charge": "ch_1"})
    assert fake.subs["sub_A"]["status"] == "canceled"
    assert await _audited(factory) == ["action=ended"]


@pytest.mark.parametrize("older", [True, False])
async def test_two_deliveries_at_once_act_and_record_once(factory, fake, older):
    await _older_month(factory, fake)
    if not older:
        del fake.invoice_ends["in_1"]
    fake.on_request = lambda method, path: time.sleep(0.2)
    start = len(fake.calls)
    event = {"status": "lost", "charge": "ch_1"}
    await asyncio.gather(*[_deliver(factory, "charge.dispute.closed", event) for _ in range(2)])
    changes = [
        c for c in fake.calls[start:] if c[0] != "get" and c[1].startswith("/v1/subscriptions/")
    ]
    assert len(changes) == 1
    assert await _audited(factory) == [f"action={'renewal_stopped' if older else 'ended'}"]
