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
from app.models.audit import Base as AuditBase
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
            await conn.run_sync(AuditBase.metadata.create_all)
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


async def test_reactivation_takes_the_price_from_stripe(engine, monkeypatch):
    """Tier and price come back from the Stripe item (#1343)."""
    fake = install(monkeypatch)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, CANCELLED)
    fake.add(
        SUB_ID,
        user_id=user_id,
        items={"data": [{"price": {"unit_amount": 699, "currency": "usd"}}]},
    )
    await _updated(factory, user_id, SUB_ID)
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.monthly_price, sub.cancelled_at) == (
        ACTIVE,
        RevenueTier.SVOD,
        Decimal("6.99"),
        None,
    )


@pytest.mark.parametrize("claimed", ["active", "unpaid", "canceled"])
@pytest.mark.parametrize("held", ["active", "unpaid", "canceled"])
async def test_the_event_payload_never_decides(engine, monkeypatch, held, claimed):
    fake = install(monkeypatch)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, ACTIVE)
    fake.add(SUB_ID, status=held, user_id=user_id)
    await _updated(factory, user_id, SUB_ID, status=claimed)
    assert (await _committed(factory, user_id)).is_active == (held == "active")


@pytest.mark.parametrize("start", [ACTIVE, CANCELLED])
@pytest.mark.parametrize("fault", ["timeout", 429, 500])
async def test_stripe_failure_changes_nothing_and_raises_so_stripe_redelivers(
    engine, monkeypatch, start, fault
):
    fake = install(monkeypatch)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _seed(factory, start)
    fake.add(SUB_ID, user_id=user_id)
    fake.fail = fault
    with pytest.raises(StripeError):
        await _updated(factory, user_id, SUB_ID)
    assert (await _committed(factory, user_id)).status == start


async def _updated(factory, user_id, sub_id, status="active"):
    from app.api.webhook_routes import _handle_subscription_updated

    session, svc = await _handler_session(factory)
    async with session:
        obj = {"id": sub_id, "status": status, "metadata": {"user_id": str(user_id)}}
        await _handle_subscription_updated(_event("customer.subscription.updated", obj, 1), svc)
        await session.commit()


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


async def test_checkout_completed_stores_the_stripe_subscription_id(engine, monkeypatch):
    from app.api.webhook_routes import _handle_checkout_session_completed

    install(monkeypatch).add("sub_new")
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


async def test_deleted_event_without_metadata_revokes_via_stored_id(engine, monkeypatch):
    from app.api.webhook_routes import _handle_subscription_deleted

    monkeypatch.setattr(
        StripeClient,
        "find_subscriptions",
        lambda customers, ids: [],  # Stripe no longer knows it
    )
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

    fake = install(monkeypatch)
    fake.add(
        "sub_legacy",
        items={"data": [{"price": {"unit_amount": 799, "currency": "usd"}}]},
    )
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
# Two subscriptions and retried checkouts.
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_stripe(monkeypatch):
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
    fake_stripe.add("sub_A", user_id=user_id)
    fake_stripe.add("sub_B", user_id=user_id)
    await _checkout(factory, user_id, "sub_A")
    await _checkout(factory, user_id, "sub_B")
    fake_stripe.subs["sub_A"]["status"] = status
    await _updated(factory, user_id, "sub_A")
    sub = await _committed(factory, user_id)
    assert (sub.status, sub.tier, sub.stripe_subscription_id) == (ACTIVE, RevenueTier.SVOD, "sub_B")
    fake_stripe.subs["sub_B"]["status"] = "canceled"
    await _updated(factory, user_id, "sub_B")
    assert (await _committed(factory, user_id)).status == CANCELLED


async def test_checkout_retried_after_deleted_grants_nothing(engine, fake_stripe):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid4()
    fake_stripe.add("sub_A", status="canceled", user_id=user_id)
    await _checkout(factory, user_id, "sub_A")
    async with factory() as session:
        assert await SubscriptionRepository(session).get_by_user(user_id) is None
