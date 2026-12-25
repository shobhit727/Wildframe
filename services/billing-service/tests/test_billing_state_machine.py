"""Every delivery order of the Stripe events, with duplicates (docs/billing-state.md).

Invariants: paid means access; ended means no access. Real PostgreSQL, the real
handlers and SDK, Stripe faked at the HTTP boundary.
"""

import asyncio
import itertools
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.webhook_routes import (
    _handle_checkout_session_completed,
    _handle_subscription_deleted,
    _handle_subscription_updated,
)
from app.models import RevenueTier, SubscriptionStatus
from app.repositories import SubscriptionRepository
from tests._fake_stripe import install
from tests.test_stripe_sync_ordering import (  # noqa: F401 - fixtures
    _event,
    _handler_session,
    engine,
    postgres_url,
)

HANDLERS = {
    "checkout": ("checkout.session.completed", _handle_checkout_session_completed),
    "active": ("customer.subscription.updated", _handle_subscription_updated),
    "deleted": ("customer.subscription.deleted", _handle_subscription_deleted),
}


async def _deliver(factory, user_id, kind, sub_id, created):
    name, handler = HANDLERS[kind]
    if kind == "checkout":
        obj = {"id": f"cs_{sub_id}", "subscription": sub_id, "customer": f"cus_{user_id}"}
        obj["metadata"] = {"user_id": str(user_id), "tier": "svod"}
    else:
        obj = {"id": sub_id, "status": "active", "metadata": {"user_id": str(user_id)}}
    session, svc = await _handler_session(factory)
    async with session:
        await handler(_event(name, obj, created), svc)
        await session.commit()


async def _access(factory, user_id):
    async with factory() as session:
        repo = SubscriptionRepository(session)
        await repo.expire_if_over(user_id)
        row = await repo.get_by_user(user_id)
        return bool(
            row
            and row.status == SubscriptionStatus.ACTIVE
            and row.is_active
            and row.tier == RevenueTier.SVOD
        )


# (name, events as (kind, subscription, created), subscriptions Stripe has ended, access at the end)
SCENARIOS = [
    ("paid", [("checkout", "A", 1), ("active", "A", 1), ("active", "A", 2)], set(), True),
    (
        "ended",
        [("checkout", "A", 1), ("active", "A", 2), ("deleted", "A", 2), ("deleted", "A", 2)],
        set(),
        False,
    ),
    (
        "old one ended, new one paid",
        [("checkout", "A", 1), ("deleted", "A", 3), ("checkout", "B", 4), ("active", "B", 4)],
        {"A"},
        True,
    ),
    (
        "bought, ended, bought again, ended",
        [("checkout", "A", 1), ("deleted", "A", 3), ("checkout", "B", 4), ("deleted", "B", 5)],
        {"A"},
        False,
    ),
]


@pytest.mark.parametrize(
    "events,already_ended,expected", [s[1:] for s in SCENARIOS], ids=[s[0] for s in SCENARIOS]
)
async def test_every_delivery_order(
    engine, monkeypatch, events, already_ended, expected  # noqa: F811
):
    fake = install(monkeypatch)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    wrong = []
    loop = asyncio.get_running_loop()
    for order in set(itertools.permutations(events)):
        # Also: every "deleted" that follows an event directly may instead arrive
        # while that event is reading Stripe, after Stripe has answered.
        races = [None] + [i for i, e in enumerate(order[1:]) if e[0] == "deleted"]
        for race in races:
            user_id, tag = uuid4(), uuid4().hex[:8]
            for _, name, _ in events:
                status = "canceled" if name in already_ended else "active"
                fake.add(f"sub_{tag}{name}", status=status, user_id=user_id)

            async def send(event, user_id=user_id, tag=tag):
                kind, name, created = event
                if kind == "deleted":  # Stripe ends it no later than it says so
                    fake.subs[f"sub_{tag}{name}"]["status"] = "canceled"
                await _deliver(factory, user_id, kind, f"sub_{tag}{name}", created)

            pending = list(order)
            while pending:
                event = pending.pop(0)
                if race is not None and len(pending) == len(order) - race - 1:
                    late = pending.pop(0)
                    fired = []

                    def during(method, path, late=late, fired=fired):
                        fake.on_request = None
                        fired.append(asyncio.run_coroutine_threadsafe(send(late), loop))
                        try:  # it waits for the first one's lock, if that holds it
                            fired[0].result(timeout=0.2)
                        except TimeoutError:
                            pass

                    fake.on_request = during
                    await send(event)
                    fake.on_request = None
                    if fired:
                        await asyncio.wrap_future(fired[0])
                    else:  # the event asked Stripe nothing
                        await send(late)
                else:
                    await send(event)
            if await _access(factory, user_id) != expected:
                wrong.append(([(k, n) for k, n, _ in order], race))
    assert not wrong, f"{len(wrong)} orders break the invariant, e.g. {wrong[0]}"
