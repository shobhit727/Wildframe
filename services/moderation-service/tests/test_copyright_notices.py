"""Copyright notices and official orders, from the form to the decision.

The app runs against a real PostgreSQL (``TEST_DATABASE_URL`` or a container):
row locks and parallel requests are part of what is tested. The other services
are one fake behind a real httpx transport.
"""

import asyncio
import json
import os
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import fakeredis
import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.postgres import PostgresContainer

from app import notices
from app.core import content_client
from app.core.database import DatabaseManager
from app.core.settings import Settings, settings
from app.main import create_app
from app.models import Base, CreatorStrike, OutboxEvent
from app.models.dmca import Base as NoticeBase
from app.models.dmca import DMCATakedown, NoticeMessage

# Kept before the autouse fixture in conftest replaces httpx.AsyncClient.
RealClient = httpx.AsyncClient
ADMIN = uuid4()
CREATOR = uuid4()
BASE = "/api/v1/moderation"


class World:
    """content, notification, creators and auth services."""

    def __init__(self):
        self.titles: dict[str, str | None] = {}
        self.holds: set[tuple[str, str]] = set()
        self.messages: list[dict] = []
        self.suspended: list[str] = []
        self.releases = 0
        self.down: set[str] = set()

    def title(self, creator=CREATOR):
        content_id = str(uuid4())
        self.titles[content_id] = str(creator) if creator else None
        return content_id

    def hidden(self, content_id):
        return any(held == content_id for held, _ in self.holds)

    async def handle(self, request):
        host, path = request.url.host, request.url.path
        if host in self.down:
            raise httpx.ConnectError("down", request=request)
        await asyncio.sleep(0.01)  # let parallel requests overlap
        parts = path.split("/")
        if "holds" in parts:
            assert request.headers["X-Internal-Token"] == "content-token"
            content_id, hold_id = parts[-3], parts[-1]
            if request.method == "PUT":
                self.holds.add((content_id, hold_id))
            elif (content_id, hold_id) in self.holds:
                self.holds.remove((content_id, hold_id))
                self.releases += 1
            else:
                return httpx.Response(404, json={"detail": "No such hold"})
            return httpx.Response(200, json={})
        if path == "/api/v1/internal/messages":
            assert request.headers["X-Internal-Token"] == "notification-token"
            self.messages.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "sent"})
        if path.endswith("/suspend"):
            self.suspended.append(parts[-2])
            return httpx.Response(200, json={})
        if path.startswith("/api/v1/content/"):
            content_id = parts[-1]
            if content_id not in self.titles or self.hidden(content_id):
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"creator_id": self.titles[content_id]})
        return httpx.Response(200, json={})  # auth introspection


@pytest.fixture
async def world(monkeypatch):
    fake = World()
    transport = httpx.MockTransport(fake.handle)
    monkeypatch.setattr(httpx, "AsyncClient", partial(RealClient, transport=transport))
    monkeypatch.setattr(
        content_client,
        "_client",
        RealClient(transport=transport, base_url="http://content-service"),
    )

    async def verify(token, **kwargs):
        sub, role, kind = token.split("|")[:3]
        if kind != kwargs["expected_type"]:
            raise AssertionError("wrong token type")
        claims = {"sub": sub, "role": role, "arv": 0, "av": 0}
        if kind == "admin_step_up":
            claims |= {"scope": "admin:destructive", "amr": ["pwd"], "jti": token}
        return claims

    monkeypatch.setattr("app.api.moderation_routes.verify_token_with_jwks", verify)
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "app.api.routes.dmca.redis.from_url",
        lambda *a, **k: fakeredis.FakeAsyncRedis(server=server),
    )
    monkeypatch.setattr(settings, "CONTENT_INTERNAL_TOKEN", "content-token")
    monkeypatch.setattr(settings, "NOTIFICATION_INTERNAL_TOKEN", "notification-token")
    return fake


@pytest.fixture
async def sessions(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    with ExitStack() as stack:
        if not url:
            url = stack.enter_context(PostgresContainer("postgres:15")).get_connection_url()
        engine = create_async_engine(
            make_url(url).set(drivername="postgresql+asyncpg"), poolclass=NullPool
        )
        async with engine.begin() as conn:
            for base in (Base, NoticeBase):
                await conn.run_sync(base.metadata.drop_all)
                await conn.run_sync(base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(DatabaseManager, "session_factory", factory)
        yield factory
        async with engine.begin() as conn:
            for base in (NoticeBase, Base):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
async def api(world, sessions):
    async with RealClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        yield client


def user(sub=CREATOR):
    return {"Authorization": f"Bearer {sub}|user|access"}


def admin(step_up=False):
    headers = {"Authorization": f"Bearer {ADMIN}|admin|access"}
    if step_up:
        headers["X-Admin-Reauth"] = f"{ADMIN}|admin|admin_step_up|{uuid4()}"
    return headers


def form(content_id, **changes):
    return {
        "content_id": content_id,
        "claimant_name": "Rita Holder",
        "reporter_email": "rita@example.com",
        "claimant_address": "1 Film Street",
        "country": "US",
        "work_description": "My film",
        "reason": "This is a copy of my film",
        "good_faith": True,
        "accurate_and_authorised": True,
        "signature": "Rita Holder",
    } | changes


COUNTER = {
    "name": "Carl Creator",
    "address": "2 Studio Road",
    "counter_reason": "I made it",
    "removed_by_mistake": True,
    "consent_to_jurisdiction": True,
    "signature": "Carl Creator",
}


async def file(api, world, **changes):
    content_id = changes.pop("content_id", None) or world.title()
    response = await api.post(f"{BASE}/notices", json=form(content_id, **changes))
    assert response.status_code == 201, response.text
    listed = await api.get(f"{BASE}/notices", headers=admin())
    notice = next(n for n in listed.json()["items"] if n["receipt"] == response.json()["receipt"])
    return notice["id"], content_id


async def decide(api, notice_id, decision="accept"):
    return await api.post(
        f"{BASE}/notices/{notice_id}/decision",
        json={"decision": decision, "reason": "checked the files"},
        headers=admin(step_up=True),
    )


async def accepted(api, world, **changes):
    notice_id, content_id = await file(api, world, **changes)
    assert (await decide(api, notice_id)).status_code == 200
    return notice_id, content_id


async def countered(api, world, **changes):
    notice_id, content_id = await accepted(api, world, **changes)
    response = await api.post(f"{BASE}/notices/{notice_id}/counter", json=COUNTER, headers=user())
    assert response.status_code == 200, response.text
    return notice_id, content_id


async def rows(sessions, model):
    async with sessions() as db:
        return list((await db.execute(select(model))).scalars())


async def make_due(sessions):
    async with sessions() as db:
        await db.execute(
            update(DMCATakedown).values(restore_due_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()


async def status_of(sessions, notice_id):
    async with sessions() as db:
        return (await db.get(DMCATakedown, UUID(notice_id))).status


# -- the form -------------------------------------------------------------------


async def test_signed_out_notice_gets_a_receipt_and_an_email(api, world, sessions):
    notice_id, content_id = await file(api, world, reason="Buy pills at spam.example")
    assert not world.hidden(content_id), "filing alone must not remove anything"
    await notices.run_once(sessions)
    (mail,) = world.messages
    assert mail["channel"] == "email" and mail["email_address"] == "rita@example.com"
    assert "CN-" in mail["message"]
    assert "spam.example" not in mail["message"] and "Rita" not in mail["message"]


@pytest.mark.parametrize(
    "changes",
    [
        {"good_faith": False},
        {"accurate_and_authorised": False},
        {"status": "accepted"},
        {"creator_id": str(uuid4())},
        {"receipt": "CN-MINE"},
        {"reporter_email": "a@example.com,victim@example.com"},
        {"reason": "   "},
        {"reason": "x" * 4001},
    ],
)
async def test_incomplete_or_forged_forms_are_refused(api, world, sessions, changes):
    response = await api.post(f"{BASE}/notices", json=form(world.title(), **changes))
    assert response.status_code == 422
    assert await rows(sessions, DMCATakedown) == []


async def test_a_notice_for_an_unknown_title_is_refused(api, world, sessions):
    response = await api.post(f"{BASE}/notices", json=form(str(uuid4())))
    assert response.status_code == 404
    world.down.add("content-service")
    assert (await api.post(f"{BASE}/notices", json=form(world.title()))).status_code == 503
    assert await rows(sessions, DMCATakedown) == []


async def test_a_resend_is_one_notice_but_a_forgery_cannot_swallow_a_real_one(
    api, world, sessions, monkeypatch
):
    monkeypatch.setattr(settings, "NOTICES_PER_EMAIL_PER_DAY", 2)
    content_id = world.title()
    forged = form(content_id, reason="nonsense in Rita's name")
    first = await api.post(f"{BASE}/notices", json=forged)
    again = await api.post(f"{BASE}/notices", json=forged)
    assert first.json() == again.json()
    for n in range(3):
        assert (
            await api.post(f"{BASE}/notices", json=form(content_id, reason=f"real {n}"))
        ).status_code == 201
    assert len(await rows(sessions, DMCATakedown)) == 4
    assert len(await rows(sessions, NoticeMessage)) == 2, "e-mail to one address is capped"


async def test_free_text_is_kept_word_for_word_as_json(api, world):
    text = "<script>alert(1)</script> at <a minute 3 > 2, <name@host>\x07"
    notice_id, _ = await file(api, world, reason=text)
    response = await api.get(f"{BASE}/notices/{notice_id}", headers=admin())
    assert response.headers["content-type"] == "application/json"
    assert response.json()["reason"] == text.rstrip("\x07")


async def test_personal_details_are_for_staff_only(api, world, sessions):
    notice_id, _ = await accepted(api, world)
    async with sessions() as db:
        receipt = (await db.get(DMCATakedown, UUID(notice_id))).receipt
    public = (await api.get(f"{BASE}/notices/receipt/{receipt}")).json()
    assert set(public) == {"receipt", "status", "received_at", "decided_at"}
    mine = await api.get(f"{BASE}/notices/mine", headers=user())
    assert mine.json()["items"][0]["reason"] == "checked the files"
    assert "rita" not in mine.text.lower() and "Film Street" not in mine.text
    assert (await api.get(f"{BASE}/notices/mine", headers=user(uuid4()))).json()["items"] == []
    for path in (f"{BASE}/notices", f"{BASE}/notices/{notice_id}", f"{BASE}/orders"):
        assert (await api.get(path)).status_code == 401
        assert (await api.get(path, headers=user())).status_code == 403


# -- the decision ---------------------------------------------------------------


async def test_staff_actions_need_a_fresh_single_use_step_up(api, world):
    notice_id, content_id = await file(api, world)
    body = {"decision": "accept", "reason": "r"}
    url = f"{BASE}/notices/{notice_id}/decision"
    assert (await api.post(url, json=body, headers=admin())).status_code == 403
    assert (await api.post(url, json=body, headers=user())).status_code == 403
    grant = admin(step_up=True)
    assert (await api.post(url, json=body, headers=grant)).status_code == 200
    assert (await api.post(url, json=body, headers=grant)).status_code == 403
    assert world.hidden(content_id)


async def test_accept_hides_strikes_tells_and_audits(api, world, sessions):
    notice_id, content_id = await accepted(api, world)
    assert world.hidden(content_id)
    assert (await decide(api, notice_id)).status_code == 200
    assert (await decide(api, notice_id, "reject")).status_code == 409
    (strike,) = await rows(sessions, CreatorStrike)
    assert str(strike.related_notice_id) == notice_id and strike.creator_id == CREATOR
    await notices.run_once(sessions)
    (note,) = [m for m in world.messages if m["channel"] == "in-app"]
    assert note["user_id"] == str(CREATOR) and "checked the files" in note["message"]
    assert f"/notices/counter/{notice_id}" in note["message"][:200]
    audit = (await api.get(f"{BASE}/notices/{notice_id}", headers=admin())).json()["audit"]
    assert [a["action"] for a in audit] == ["filed", "accepted"]
    assert audit[1]["actor_id"] == str(ADMIN)


async def test_reject_gives_a_reason_and_hides_nothing(api, world, sessions):
    notice_id, content_id = await file(api, world)
    assert (await decide(api, notice_id, "reject")).status_code == 200
    assert (await decide(api, notice_id, "reject")).status_code == 200
    await notices.run_once(sessions)
    assert "checked the files" in world.messages[-1]["message"]
    assert not world.hidden(content_id)
    assert await rows(sessions, CreatorStrike) == []


async def test_nothing_is_recorded_when_the_title_cannot_be_hidden(api, world, sessions):
    notice_id, content_id = await file(api, world)
    world.down.add("content-service")
    assert (await decide(api, notice_id)).status_code == 502
    assert await status_of(sessions, notice_id) == "pending"
    assert await rows(sessions, CreatorStrike) == []


async def test_a_failed_suspension_leaves_the_title_shown(api, world, sessions, monkeypatch):
    monkeypatch.setattr(settings, "STRIKES_BEFORE_SUSPENSION", 1)
    notice_id, content_id = await file(api, world)
    world.down.add("creators-service")
    assert (await decide(api, notice_id)).status_code == 502
    assert not world.hidden(content_id)
    assert await status_of(sessions, notice_id) == "pending"


async def test_repeat_cases_reach_the_existing_strike_limit(api, world, sessions):
    for n in range(3):
        await accepted(api, world, reason=f"copy {n}")
        assert bool(world.suspended) == (n == 2)
    assert world.suspended == [str(CREATOR)]
    assert [e.topic for e in await rows(sessions, OutboxEvent)] == ["creator.suspended"]


@pytest.mark.parametrize("second", ["accept", "reject"])
async def test_parallel_decisions_apply_once(api, world, sessions, second):
    notice_id, content_id = await file(api, world)
    one, two = await asyncio.gather(decide(api, notice_id), decide(api, notice_id, second))
    final = await status_of(sessions, notice_id)
    assert sorted([one.status_code, two.status_code]) == (
        [200, 200] if second == "accept" else [200, 409]
    )
    assert world.hidden(content_id) == (final == "accepted")
    assert len(await rows(sessions, CreatorStrike)) == (1 if final == "accepted" else 0)


# -- counter-notice and the clock ------------------------------------------------


async def test_only_the_creator_of_the_title_can_counter(api, world, sessions):
    notice_id, _ = await accepted(api, world)
    url = f"{BASE}/notices/{notice_id}/counter"
    assert (await api.post(url, json=COUNTER)).status_code == 401
    for stranger in (uuid4(), ADMIN):
        assert (await api.post(url, json=COUNTER, headers=user(stranger))).status_code == 404
    assert await status_of(sessions, notice_id) == "accepted"
    missing = f"{BASE}/notices/{uuid4()}/counter"
    assert (await api.post(missing, json=COUNTER, headers=user())).status_code == 404
    incomplete = COUNTER | {"consent_to_jurisdiction": False}
    assert (await api.post(url, json=incomplete, headers=user())).status_code == 422


async def test_counter_starts_the_clock_once_and_tells_the_sender(api, world, sessions):
    notice_id, content_id = await countered(api, world)
    (before,) = await rows(sessions, DMCATakedown)
    again = await api.post(f"{BASE}/notices/{notice_id}/counter", json=COUNTER, headers=user())
    assert again.status_code == 200
    (after,) = await rows(sessions, DMCATakedown)
    assert after.restore_due_at == before.restore_due_at
    assert after.restore_due_at == notices.add_business_days(after.counter_filed_at, 12)
    assert await notices.restore_due(sessions()) == 0
    await notices.run_once(sessions)
    assert any("2 Studio Road" in m["message"] for m in world.messages)
    assert world.hidden(content_id)


async def test_the_title_returns_once_even_with_two_workers(api, world, sessions):
    notice_id, content_id = await countered(api, world)
    await make_due(sessions)
    async with sessions() as one, sessions() as two:
        done = await asyncio.gather(notices.restore_due(one), notices.restore_due(two))
    assert sorted(done) == [0, 1]
    assert await notices.restore_due(sessions()) == 0
    assert not world.hidden(content_id) and world.releases == 1
    assert await status_of(sessions, notice_id) == "restored"
    assert [s.is_active for s in await rows(sessions, CreatorStrike)] == [False]


async def test_a_restore_that_fails_is_tried_again(api, world, sessions):
    notice_id, content_id = await countered(api, world)
    await make_due(sessions)
    world.down.add("content-service")
    async with sessions() as db:
        assert await notices.restore_due(db) == 0
    assert await status_of(sessions, notice_id) == "countered"
    world.down.clear()
    await notices.run_once(sessions)
    assert not world.hidden(content_id)


async def test_a_court_case_stops_the_clock(api, world, sessions):
    notice_id, content_id = await countered(api, world)
    response = await api.post(
        f"{BASE}/notices/{notice_id}/court-case",
        json={"reason": "case 12/2026"},
        headers=admin(step_up=True),
    )
    assert response.status_code == 200
    await make_due(sessions)
    await notices.run_once(sessions)
    assert world.hidden(content_id)
    assert await status_of(sessions, notice_id) == "court"


async def test_court_case_and_job_at_once_leave_one_consistent_answer(api, world, sessions):
    notice_id, content_id = await countered(api, world)
    await make_due(sessions)
    court = api.post(
        f"{BASE}/notices/{notice_id}/court-case",
        json={"reason": "case"},
        headers=admin(step_up=True),
    )
    response, _ = await asyncio.gather(court, notices.run_once(sessions))
    final = await status_of(sessions, notice_id)
    assert (final, response.status_code) in {("court", 200), ("restored", 409)}
    assert world.hidden(content_id) == (final == "court")


async def test_staff_can_undo_a_takedown(api, world, sessions):
    notice_id, content_id = await accepted(api, world)
    for _ in range(2):
        response = await api.post(
            f"{BASE}/notices/{notice_id}/restore",
            json={"reason": "wrong title"},
            headers=admin(step_up=True),
        )
        assert response.status_code == 200
    assert not world.hidden(content_id) and world.releases == 1
    assert len(await rows(sessions, DMCATakedown)) == 1, "nothing is deleted"


def test_business_days_skip_weekends():
    friday = datetime(2026, 12, 25, 12, tzinfo=UTC)
    assert notices.add_business_days(friday, 1) == friday + timedelta(days=3)
    assert notices.add_business_days(friday, 10) == friday + timedelta(days=14)


@pytest.mark.parametrize("days", [9, 15])
def test_the_us_wait_stays_within_10_to_14_business_days(days):
    with pytest.raises(ValueError):
        Settings(COUNTER_NOTICE_WAIT_BUSINESS_DAYS={"US": days})


# -- official orders ----------------------------------------------------------


async def test_official_orders_are_queued_by_deadline_and_measured(api, world, sessions):
    now = datetime.now(UTC)
    content_id = world.title()

    def order(reference, hours):
        return {
            "reference": reference,
            "authority": "A court",
            "country": "IN",
            "content_id": content_id,
            "instructions": "Remove it",
            "received_at": (now - timedelta(hours=5)).isoformat(),
            "deadline_at": (now + timedelta(hours=hours)).isoformat(),
        }

    for reference, hours in (("later", 30), ("late", -1), ("soon", 0.5)):
        created = await api.post(f"{BASE}/orders", json=order(reference, hours), headers=admin())
        assert created.status_code == 201
    bad = order("bad", -6)
    assert (await api.post(f"{BASE}/orders", json=bad, headers=admin())).status_code == 422
    listed = (await api.get(f"{BASE}/orders", headers=admin())).json()["items"]
    assert [(o["reference"], o["overdue"]) for o in listed] == [
        ("late", True),
        ("soon", False),
        ("later", False),
    ]
    await notices.run_once(sessions)
    assert notices.ORDERS_OVERDUE._value.get() == 1
    assert notices.ORDERS_DUE_SOON._value.get() == 1

    url = f"{BASE}/orders/{listed[0]['id']}/complete"
    body = {"outcome": "removed", "hide_title": True}
    assert (await api.post(url, json=body, headers=admin())).status_code == 403
    for _ in range(2):
        assert (await api.post(url, json=body, headers=admin(step_up=True))).status_code == 200
    assert world.hidden(content_id)
    undo = await api.post(
        f"{BASE}/orders/{listed[0]['id']}/restore",
        json={"reason": "order lifted"},
        headers=admin(step_up=True),
    )
    assert undo.status_code == 200 and not world.hidden(content_id)


# -- the job and the calls it makes --------------------------------------------


async def test_messages_wait_while_notification_service_is_down(api, world, sessions):
    await file(api, world)
    world.down.add("notification-service")
    await notices.run_once(sessions)
    (waiting,) = await rows(sessions, NoticeMessage)
    assert waiting.sent_at is None and waiting.attempts == 1
    assert waiting.next_attempt_at > datetime.now(UTC)


async def test_one_failing_step_does_not_stop_the_others(api, world, sessions, monkeypatch):
    await file(api, world)

    async def broken(db):
        raise RuntimeError("boom")

    monkeypatch.setattr(notices, "restore_due", broken)
    await notices.run_once(sessions)
    assert len(world.messages) == 1


async def test_production_app_serves_the_notice_routes(api):
    assert (await api.get(f"{BASE}/notices/receipt/CN-NONE")).status_code == 404
