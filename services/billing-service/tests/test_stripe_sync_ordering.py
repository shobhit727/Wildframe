"""A stale Stripe event must never overwrite a newer one, in either order.

``sync_subscription_from_stripe`` used to read the subscription with a plain
SELECT, compare ``event_created`` with ``last_stripe_event_ts`` and write.
Billing runs READ COMMITTED and Stripe sends ``customer.subscription.updated``
and ``.deleted`` close together, each with its own event id (so each passes the
webhook inbox claim). Two workers could both read the pre-update row, both pass
the guard, and the stale event decided the final status while the watermark
moved backwards.

These tests drive the real service over two real PostgreSQL sessions (SQLite
ignores ``FOR UPDATE``). The interleaving is fixed without sleeps: the first
event runs to completion but does not commit, the second starts as a task, and
the test waits until that task has finished or is blocked on a row lock held by
the first (``pg_blocking_pids``) before committing the first. The committed
result must equal applying the events in ``created`` order.

Needs PostgreSQL: ``TEST_DATABASE_URL`` (CI sets it), else a throwaway
``postgres:15`` container via testcontainers.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.billing_routes import get_billing_service
from app.core.stripe_client import StripeClient, StripeError
from app.models import Base, RevenueTier, Subscription, SubscriptionStatus
from app.repositories import SubscriptionRepository
from tests._fake_stripe import install

_DEADLINE_SECONDS = 30
ACTIVE, CANCELLED = SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED
SUB_ID = "sub_test"
_REAL_RETRIEVE = StripeClient.retrieve_subscription


@pytest.fixture(autouse=True)
def stripe_says_active(monkeypatch):
    """Stripe's API confirms the subscription is active (a re-grant needs that)."""
    monkeypatch.setattr(
        StripeClient, "retrieve_subscription", lambda sub_id: {"id": sub_id, "status": "active"}
    )


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    """TEST_DATABASE_URL, or a throwaway postgres:15 container."""
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:15") as postgres:
        yield postgres.get_connection_url()


@pytest_asyncio.fixture
async def engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """Engine on a private, committed schema (dropped afterwards)."""
    url = make_url(postgres_url).set(drivername="postgresql+asyncpg")
    schema = f"tsync_{uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with scoped.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield scoped
    finally:
        await scoped.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def _seed(factory: async_sessionmaker[AsyncSession], start: SubscriptionStatus) -> UUID:
    user_id = uuid4()
    async with factory() as session:
        sub = await SubscriptionRepository(session).create(
            user_id, RevenueTier.SVOD, Decimal("9.99")
        )
        if start == CANCELLED:
            sub.status = CANCELLED
            sub.is_active = False
            sub.tier = RevenueTier.AVOD
            sub.monthly_price = Decimal("0.00")
        await session.commit()
    return user_id


async def _committed(factory: async_sessionmaker[AsyncSession], user_id: UUID) -> Subscription:
    async with factory() as session:
        return (
            await session.execute(select(Subscription).where(Subscription.user_id == user_id))
        ).scalar_one()


async def _finished_or_blocked(task: asyncio.Task, engine: AsyncEngine, pid: int) -> None:
    """Latch: return once ``task`` has finished or ``pid`` waits on a lock."""
    async with engine.connect() as monitor:
        while not task.done():
            blocked = await monitor.execute(
                text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
            )
            if blocked.scalar_one():
                return
            await asyncio.sleep(0.005)


async def _deliver(factory, user_id: UUID, stripe_status: str, created: int) -> None:
    """One webhook delivery, redelivered as Stripe does when we answer 5xx."""
    for attempt in range(3):
        async with factory() as session:
            svc = await get_billing_service(session)
            try:
                await svc.sync_subscription_from_stripe(
                    user_id, stripe_status, created, stripe_subscription_id=SUB_ID
                )
                await session.commit()
                return
            except StripeError:
                await session.rollback()
                if attempt == 2:
                    raise


# (start status, [(stripe status, created), ...], expected final status, expected watermark)
SCENARIOS = {
    "stale-cancel-vs-newer-reactivation": (
        ACTIVE,
        [("unpaid", 1000), ("active", 2000)],
        ACTIVE,
        2000,
    ),
    "newer-cancel-vs-stale-active": (
        CANCELLED,
        [("canceled", 2000), ("active", 1000)],
        CANCELLED,
        2000,
    ),
    "newer-cancel-vs-stale-active-from-active": (
        ACTIVE,
        [("canceled", 2000), ("active", 1000)],
        CANCELLED,
        2000,
    ),
}


@pytest.mark.parametrize("arrival_reversed", [False, True], ids=["listed-first", "listed-second"])
@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_first_event_uncommitted_second_arrives(engine, scenario, arrival_reversed):
    """Event 1 holds its (uncommitted) write while event 2 runs on another session."""
    start, events, want_status, want_ts = SCENARIOS[scenario]
    if arrival_reversed:
        events = events[::-1]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, start)

    (st1, ts1), (st2, ts2) = events
    async with asyncio.timeout(_DEADLINE_SECONDS):
        async with factory() as first, factory() as second:
            svc1 = await get_billing_service(first)
            svc2 = await get_billing_service(second)
            await svc1.sync_subscription_from_stripe(
                user_id, st1, ts1, stripe_subscription_id=SUB_ID
            )
            await first.flush()
            pid = (await second.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            task = asyncio.create_task(
                svc2.sync_subscription_from_stripe(user_id, st2, ts2, stripe_subscription_id=SUB_ID)
            )
            try:
                await _finished_or_blocked(task, engine, pid)
                await first.commit()
                try:
                    await task
                    await second.commit()
                except StripeError:  # 500 to Stripe, which redelivers
                    await second.rollback()
                    await _deliver(factory, user_id, st2, ts2)
            finally:
                if not task.done():
                    task.cancel()

    sub = await _committed(factory, user_id)
    assert (sub.status, sub.is_active, sub.last_stripe_event_ts) == (
        want_status,
        want_status == ACTIVE,
        want_ts,
    ), f"stale event decided the outcome: {sub.status} active={sub.is_active} ts={sub.last_stripe_event_ts}"


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_concurrent_events_repeated(engine, scenario):
    """Unsynchronised gather, 20 times: the newest event always wins."""
    start, events, want_status, want_ts = SCENARIOS[scenario]
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with asyncio.timeout(_DEADLINE_SECONDS):
        for _ in range(20):
            user_id = await _seed(factory, start)
            await asyncio.gather(*(_deliver(factory, user_id, st, ts) for st, ts in events))
            sub = await _committed(factory, user_id)
            assert (sub.status, sub.last_stripe_event_ts) == (want_status, want_ts)


def test_subscription_read_for_sync_takes_a_row_lock():
    """Compiled SQL carries FOR UPDATE (the lock itself is proven above)."""
    captured = []

    class _Session:
        async def execute(self, stmt):
            captured.append(stmt)
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        asyncio.run(SubscriptionRepository(_Session()).get_by_user_for_update(uuid4()))
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql


async def test_reactivation_restores_tier_and_price_under_the_lock(engine):
    """canceled -> active: tier/price come back from the Stripe item (#1343)."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    for stripe_status, created, extra in (
        ("unpaid", 1000, {}),
        ("active", 2000, {"tier": RevenueTier.SVOD, "monthly_price": Decimal("7.99")}),
    ):
        async with factory() as session:
            svc = await get_billing_service(session)
            await svc.sync_subscription_from_stripe(
                user_id, stripe_status, created, stripe_subscription_id=SUB_ID, **extra
            )
            await session.commit()
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.monthly_price, sub.cancelled_at) == (
        ACTIVE,
        RevenueTier.SVOD,
        Decimal("7.99"),
        None,
    )
    assert sub.last_stripe_event_ts == 2000


async def test_stale_active_does_not_restore_tier_on_a_cancelled_subscription(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    async with factory() as session:
        svc = await get_billing_service(session)
        await svc.sync_subscription_from_stripe(user_id, "canceled", 2000)
        await svc.sync_subscription_from_stripe(user_id, "active", 1000)
        await session.commit()
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier) == (CANCELLED, RevenueTier.AVOD)


# ---------------------------------------------------------------------------
# A cancelled subscription is never re-granted by a stale or tied event.
# Ambiguous order is settled by Stripe's API: it confirms or refuses the grant.
# ---------------------------------------------------------------------------


def _stripe_status(monkeypatch, status: str) -> list[str]:
    asked: list[str] = []

    def retrieve(sub_id: str) -> dict:
        asked.append(sub_id)
        return {"id": sub_id, "status": status}

    monkeypatch.setattr(StripeClient, "retrieve_subscription", retrieve)
    return asked


async def _sync(factory, user_id, status, created, **kw):
    async with factory() as session:
        svc = await get_billing_service(session)
        result = await svc.sync_subscription_from_stripe(
            user_id, status, created, stripe_subscription_id=kw.pop("sub_id", SUB_ID), **kw
        )
        await session.commit()
    return result


async def test_deleted_then_tied_active_does_not_regrant_when_stripe_says_canceled(
    engine, monkeypatch
):
    asked = _stripe_status(monkeypatch, "canceled")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    await _sync(factory, user_id, "canceled", 1000)
    await _sync(factory, user_id, "active", 1000)  # same second: passes the < guard
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.is_active, sub.tier, sub.monthly_price) == (
        CANCELLED,
        False,
        RevenueTier.AVOD,
        Decimal("0.00"),
    )
    assert asked == []  # the ended record alone refuses it


async def test_tied_active_regrants_only_when_stripe_confirms_active(engine, monkeypatch):
    _stripe_status(monkeypatch, "active")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    await _sync(factory, user_id, "unpaid", 1000)
    await _sync(factory, user_id, "active", 1000)
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.monthly_price) == (ACTIVE, RevenueTier.SVOD, Decimal("7.99"))


async def test_older_active_after_a_local_cancel_is_ignored_even_if_stripe_says_active(
    engine, monkeypatch
):
    """cancel_subscription watermarks the cancel; an older event is stale."""
    asked = _stripe_status(monkeypatch, "active")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    async with factory() as session:
        svc = await get_billing_service(session)
        await svc.cancel_subscription(user_id)
        await session.commit()
    await _sync(factory, user_id, "active", 1)
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.is_active, sub.tier) == (CANCELLED, False, RevenueTier.AVOD)
    assert sub.last_stripe_event_ts and sub.last_stripe_event_ts > 1
    assert asked == []


async def test_newer_active_after_a_local_cancel_needs_stripe_confirmation(engine, monkeypatch):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    async with factory() as session:
        svc = await get_billing_service(session)
        await svc.cancel_subscription(user_id)
        await session.commit()
    future = (await _committed(factory, user_id)).last_stripe_event_ts + 10

    _stripe_status(monkeypatch, "canceled")
    await _sync(factory, user_id, "active", future)
    assert (await _committed(factory, user_id)).status == CANCELLED

    _stripe_status(monkeypatch, "active")
    await _sync(factory, user_id, "active", future + 1)
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier) == (ACTIVE, RevenueTier.SVOD)


async def test_regrant_without_a_subscription_id_is_refused(engine, monkeypatch):
    asked = _stripe_status(monkeypatch, "active")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    async with factory() as session:
        svc = await get_billing_service(session)
        await svc.sync_subscription_from_stripe(user_id, "active", 5000)
        await session.commit()
    assert (await _committed(factory, user_id)).status == CANCELLED
    assert asked == []


async def test_stripe_api_failure_refuses_and_raises_so_stripe_redelivers(engine, monkeypatch):
    def boom(sub_id: str):
        raise StripeError("down")

    monkeypatch.setattr(StripeClient, "retrieve_subscription", boom)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    with pytest.raises(StripeError):
        await _sync(factory, user_id, "active", 5000)
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.last_stripe_event_ts) == (CANCELLED, None)


async def test_cancel_still_applies_without_asking_stripe(engine, monkeypatch):
    asked = _stripe_status(monkeypatch, "active")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    await _sync(factory, user_id, "canceled", 1000)
    assert (await _committed(factory, user_id)).status == CANCELLED
    assert asked == []


# --- Events with no metadata.user_id resolve through the stored Stripe id ---


async def _handler_session(factory):
    session = factory()
    return session, await get_billing_service(session)


def _event(kind: str, sub_obj: dict, created: int) -> dict:
    return {
        "id": f"evt_{uuid4().hex}",
        "type": kind,
        "created": created,
        "data": {"object": sub_obj},
    }


async def test_checkout_completed_stores_the_stripe_subscription_id(engine):
    from app.api.webhook_routes import _handle_checkout_session_completed

    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_checkout_session_completed(
            _event(
                "checkout.session.completed",
                {
                    "id": "cs_1",
                    "subscription": "sub_new",
                    "metadata": {"user_id": str(user_id), "tier": "svod"},
                },
                1,
            ),
            svc,
        )
        await session.commit()
    assert (await _committed(factory, user_id)).stripe_subscription_id == "sub_new"


async def test_deleted_event_without_metadata_revokes_via_stored_id(engine):
    from app.api.webhook_routes import _handle_subscription_deleted

    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    async with factory() as session:
        sub = (
            await session.execute(select(Subscription).where(Subscription.user_id == user_id))
        ).scalar_one()
        sub.stripe_subscription_id = "sub_stored"
        await session.commit()
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_subscription_deleted(
            _event("customer.subscription.deleted", {"id": "sub_stored", "metadata": {}}, 1000),
            svc,
        )
        await session.commit()
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier) == (CANCELLED, RevenueTier.AVOD)


async def test_legacy_subscription_without_metadata_resolves_via_its_checkout_session(
    engine, monkeypatch
):
    """Created before checkout set subscription_data.metadata and never stored."""
    from app.api.webhook_routes import _handle_subscription_updated

    _stripe_status(monkeypatch, "active")
    monkeypatch.setattr(
        StripeClient,
        "find_checkout_session_for_subscription",
        lambda sub_id: {"id": "cs_old", "client_reference_id": str(user_id)},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_subscription_updated(
            _event(
                "customer.subscription.updated",
                {
                    "id": "sub_legacy",
                    "status": "active",
                    "metadata": {},
                    "items": {"data": [{"price": {"unit_amount": 799, "currency": "usd"}}]},
                },
                9000,
            ),
            svc,
        )
        await session.commit()
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.monthly_price) == (ACTIVE, RevenueTier.SVOD, Decimal("7.99"))
    assert sub.stripe_subscription_id == "sub_legacy"


async def test_event_with_no_way_to_find_the_user_changes_nothing(engine, monkeypatch):
    from app.api.webhook_routes import _handle_subscription_updated

    monkeypatch.setattr(StripeClient, "find_checkout_session_for_subscription", lambda s: None)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    session, svc = await _handler_session(factory)
    async with session:
        await _handle_subscription_updated(
            _event("customer.subscription.updated", {"id": "sub_x", "status": "active"}, 9000), svc
        )
    assert (await _committed(factory, user_id)).status == CANCELLED


# ---------------------------------------------------------------------------
# Two subscriptions, retried checkouts, and no row lock across Stripe.
# Stripe is faked at the HTTP boundary.
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_stripe(monkeypatch, stripe_says_active):
    monkeypatch.setattr(StripeClient, "retrieve_subscription", _REAL_RETRIEVE)
    return install(monkeypatch)


async def _checkout(factory, user_id, sub_id):
    from app.api.webhook_routes import _handle_checkout_session_completed

    session, svc = await _handler_session(factory)
    async with session:
        await _handle_checkout_session_completed(
            _event(
                "checkout.session.completed",
                {
                    "id": f"cs_{sub_id}",
                    "subscription": sub_id,
                    "metadata": {"user_id": str(user_id), "tier": "svod"},
                },
                1,
            ),
            svc,
        )
        await session.commit()


@pytest.mark.parametrize("status", ["canceled", "unpaid"])
async def test_old_subscription_ending_does_not_revoke_the_paid_one(engine, fake_stripe, status):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A")
    fake_stripe.add("sub_B")
    await _checkout(factory, user_id, "sub_A")
    await _checkout(factory, user_id, "sub_B")
    await _sync(factory, user_id, status, 5000, sub_id="sub_A")
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.stripe_subscription_id) == (ACTIVE, RevenueTier.SVOD, "sub_B")
    await _sync(factory, user_id, "canceled", 5001, sub_id="sub_B")
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_confirmed_regrant_replaces_the_stored_subscription_id(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A")
    fake_stripe.add("sub_B")
    await _checkout(factory, user_id, "sub_A")
    await _sync(factory, user_id, "canceled", 10, sub_id="sub_A")
    await _sync(factory, user_id, "active", 20, sub_id="sub_B")
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.stripe_subscription_id) == (ACTIVE, "sub_B")


async def test_checkout_retried_after_deleted_grants_nothing(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A", status="canceled")
    await _checkout(factory, user_id, "sub_A")
    async with factory() as session:
        assert await SubscriptionRepository(session).get_by_user(user_id) is None


async def test_row_is_not_locked_while_stripe_is_asked(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    fake_stripe.add(SUB_ID)
    loop = asyncio.get_running_loop()
    locked_elsewhere: list[str] = []

    async def grab() -> None:
        async with factory() as other:
            await other.execute(
                select(Subscription)
                .where(Subscription.user_id == user_id)
                .with_for_update(nowait=True)
            )
            locked_elsewhere.append("free")

    def during_request(method, path):
        asyncio.run_coroutine_threadsafe(grab(), loop).result(timeout=10)

    fake_stripe.on_request = during_request
    await _sync(factory, user_id, "active", 100)
    assert locked_elsewhere == ["free"]
    assert (await _committed(factory, user_id)).status == ACTIVE


async def test_cancel_applied_while_asking_stripe_forces_redelivery(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    fake_stripe.add(SUB_ID)
    loop = asyncio.get_running_loop()

    def during_request(method, path):
        fake_stripe.on_request = None
        asyncio.run_coroutine_threadsafe(_sync(factory, user_id, "unpaid", 100), loop).result(
            timeout=10
        )

    fake_stripe.on_request = during_request
    with pytest.raises(StripeError):
        await _sync(factory, user_id, "active", 100)
    assert (await _committed(factory, user_id)).status == CANCELLED


# --- An ended subscription is remembered, whatever else was going on -------


def _deleted_during_retrieve(fake_stripe, factory, user_id, sub_id):
    """deleted(sub_id) commits after Stripe answered "active", before the grant."""
    loop = asyncio.get_running_loop()

    async def deliver() -> None:
        from app.api.webhook_routes import _handle_subscription_deleted

        session, svc = await _handler_session(factory)
        async with session:
            await _handle_subscription_deleted(
                _event(
                    "customer.subscription.deleted",
                    {"id": sub_id, "metadata": {"user_id": str(user_id)}},
                    150,
                ),
                svc,
            )
            await session.commit()

    def during_request(method, path):
        fake_stripe.on_request = None
        asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=10)

    fake_stripe.on_request = during_request


async def test_deleted_during_the_check_wins_when_another_id_is_stored(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A")
    fake_stripe.add("sub_B")
    await _checkout(factory, user_id, "sub_A")
    await _sync(factory, user_id, "canceled", 10, sub_id="sub_A")
    _deleted_during_retrieve(fake_stripe, factory, user_id, "sub_B")
    await _sync(factory, user_id, "active", 100, sub_id="sub_B")
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_deleted_during_the_first_checkout_grants_nothing(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_B")
    _deleted_during_retrieve(fake_stripe, factory, user_id, "sub_B")
    await _checkout(factory, user_id, "sub_B")
    async with factory() as session:
        assert await SubscriptionRepository(session).get_by_user(user_id) is None


async def test_another_subscriptions_events_do_not_move_the_watermark(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A")
    fake_stripe.add("sub_B")
    await _checkout(factory, user_id, "sub_A")
    await _checkout(factory, user_id, "sub_B")
    await _sync(factory, user_id, "active", 2000, sub_id="sub_A")
    await _sync(factory, user_id, "unpaid", 1990, sub_id="sub_B")
    assert (await _committed(factory, user_id)).status == CANCELLED
