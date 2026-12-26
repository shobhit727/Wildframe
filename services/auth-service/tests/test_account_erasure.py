"""Account deletion and export coordinator, against a real PostgreSQL."""

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import erasure
from app.core.settings import Settings, settings
from app.erasure_ledger import export_ledger, replay_ledger
from app.models import (
    AuthSession,
    Base,
    DataExport,
    ErasureRequest,
    LoginAudit,
    RefreshToken,
    User,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)
AFTER_GRACE = NOW + timedelta(days=14, minutes=1)
SENDABLE = AFTER_GRACE + timedelta(hours=1)


@pytest_asyncio.fixture
async def sessions():
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("set TEST_DATABASE_URL to a PostgreSQL server")
    name = f"erasure_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(server.rsplit("/", 1)[0] + "/" + name)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await admin.dispose()


@pytest.fixture(autouse=True)
def two_services(monkeypatch):
    monkeypatch.setattr(settings, "ERASURE_SERVICES", ["user-service", "other-service"])
    monkeypatch.setattr(settings, "ERASURE_GRACE_DAYS", 14)


class Bus:
    def __init__(self, down=False):
        self.down, self.sent = down, []

    async def __call__(self, service, topic, key, payload):
        if self.down:
            raise ConnectionError("broker away")
        self.sent.append((topic, payload))


class Billing:
    def __init__(self):
        self.calls, self.down = [], False

    async def __call__(self, action, user_id):
        self.calls.append((action, user_id))
        if self.down:
            raise ConnectionError("billing away")


@pytest.fixture(autouse=True)
def billing(monkeypatch):
    fake = Billing()
    monkeypatch.setattr(erasure, "call_billing", fake)
    return fake


async def make_user(sessions, email="gone@example.com"):
    async with sessions() as db:
        user = User(email=email, password_hash="h", first_name="Ann")
        db.add(user)
        await db.flush()
        db.add(RefreshToken(user_id=user.id, token_hash=str(uuid.uuid4()), expires_at=NOW))
        db.add(LoginAudit(user_id=user.id, email=email, status="success", ip_address="1.2.3.4"))
        db.add(LoginAudit(email=email, status="failed"))
        await db.commit()
        return user.id


async def ask(sessions, user_id):
    async with sessions() as db:
        row = await erasure.schedule(db, user_id, NOW)
        await db.commit()
        return row


async def get(sessions, model, key):
    async with sessions() as db:
        return await db.get(model, key)


async def count(sessions, model, *where):
    async with sessions() as db:
        return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar()


def answer(request, service, remaining=0):
    payload = {
        "request_id": str(request.id),
        "user_id": str(request.user_id),
        "service": service,
        "summary": {"remaining": remaining},
    }
    return json.dumps({"payload": payload}).encode()


async def test_grace_period_keeps_everything_and_can_be_undone(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    bus = Bus()
    await erasure.run_once(sessions, NOW + timedelta(days=13), bus)
    assert await get(sessions, User, user_id) is not None and bus.sent == []
    async with sessions() as db:
        assert await erasure.cancel(db, user_id, NOW + timedelta(days=13))
        await db.commit()
    await erasure.run_once(sessions, SENDABLE, bus)
    assert await get(sessions, User, user_id) is not None
    assert (await get(sessions, ErasureRequest, request.id)).status == "cancelled"


async def test_due_request_erases_the_account_then_publishes_after_tokens_expire(sessions):
    user_id = await make_user(sessions)
    other = await make_user(sessions, "stays@example.com")
    request = await ask(sessions, user_id)
    bus = Bus()
    await erasure.run_once(sessions, AFTER_GRACE, bus)
    assert await get(sessions, User, user_id) is None
    assert await get(sessions, User, other) is not None
    assert await count(sessions, RefreshToken, RefreshToken.user_id == user_id) == 0
    assert await count(sessions, RefreshToken) == 1
    assert await count(sessions, LoginAudit, LoginAudit.email == "gone@example.com") == 0
    assert await count(sessions, LoginAudit) == 4  # kept for the log retention period
    assert bus.sent == [], "published while old access tokens could still write data"
    await erasure.run_once(sessions, SENDABLE, bus)
    assert bus.sent == [
        ("user.deletion_requested", {"request_id": str(request.id), "user_id": str(user_id)})
    ]
    async with sessions() as db:
        assert not await erasure.cancel(db, user_id, SENDABLE)


async def test_crash_while_erasing_loses_nothing_and_is_retried(sessions, monkeypatch):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    real = erasure.erase

    async def crash(*args):
        await real(*args)
        raise RuntimeError("killed")

    monkeypatch.setattr(erasure, "erase", crash)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, User, user_id) is not None
    assert (await get(sessions, ErasureRequest, request.id)).status == "scheduled"
    monkeypatch.setattr(erasure, "erase", real)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, User, user_id) is None


async def test_unpublished_and_unanswered_requests_are_sent_again(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    await erasure.run_once(sessions, SENDABLE, Bus(down=True))
    assert (await get(sessions, ErasureRequest, request.id)).attempts == 0

    bus = Bus()
    await erasure.run_once(sessions, SENDABLE, bus)
    await erasure.record_answer(sessions, answer(request, "user-service"))
    await erasure.run_once(sessions, SENDABLE + timedelta(seconds=10), bus)
    assert len(bus.sent) == 1
    await erasure.run_once(sessions, SENDABLE + timedelta(hours=2), bus)
    assert len(bus.sent) == 2
    assert erasure.OVERDUE._value.get() == 0
    await erasure.run_once(sessions, AFTER_GRACE + timedelta(hours=25), bus)
    assert erasure.OVERDUE._value.get() == 1
    assert (await get(sessions, ErasureRequest, request.id)).status == "running"


async def test_republishing_backs_off_stops_and_can_be_queued_again(sessions, monkeypatch):
    monkeypatch.setattr(erasure.settings, "ERASURE_MAX_ATTEMPTS", 3)
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    bus = Bus()
    await erasure.run_once(sessions, AFTER_GRACE, bus)
    await erasure.run_once(sessions, SENDABLE, bus)
    wait = timedelta(seconds=erasure.settings.ERASURE_RETRY_SECONDS)
    second = SENDABLE + wait
    await erasure.run_once(sessions, second, bus)
    await erasure.run_once(sessions, second + wait, bus)  # the wait has doubled
    assert len(bus.sent) == 2
    for day in range(1, 6):
        await erasure.run_once(sessions, SENDABLE + timedelta(days=day), bus)
    assert len(bus.sent) == 3
    assert erasure.OVERDUE._value.get() == 1
    entries = await export_ledger(sessions)
    await replay_ledger(sessions, entries)
    assert (await get(sessions, ErasureRequest, request.id)).attempts == 0


async def test_renewal_is_stopped_with_the_request_and_the_plan_ends_at_deletion(sessions, billing):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, NOW, Bus())
    assert billing.calls == [("cancel-renewal", user_id)]
    await erasure.run_once(sessions, NOW + timedelta(minutes=5), Bus())
    assert len(billing.calls) == 1  # only checked again after an hour
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert billing.calls[-1] == ("end", user_id)
    assert (await get(sessions, ErasureRequest, request.id)).billing_ended_at is not None


async def test_billing_down_keeps_the_request_retries_alerts_and_blocks_completion(
    sessions, billing
):
    billing.down = True
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, NOW, Bus())
    await erasure.run_once(sessions, NOW + timedelta(hours=2), Bus())
    assert len(billing.calls) == 2
    assert erasure.BILLING_FAILING._value.get() == 1
    assert (await get(sessions, ErasureRequest, request.id)).status == "scheduled"

    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    for service in settings.ERASURE_SERVICES:
        await erasure.record_answer(sessions, answer(request, service))
    assert (await get(sessions, ErasureRequest, request.id)).status == "running"
    billing.down = False
    await erasure.run_once(sessions, SENDABLE, Bus())
    assert (await get(sessions, ErasureRequest, request.id)).status == "completed"
    assert erasure.BILLING_FAILING._value.get() == 0


async def test_withdrawing_ends_nothing(sessions, billing):
    user_id = await make_user(sessions)
    await ask(sessions, user_id)
    await erasure.run_once(sessions, NOW, Bus())
    async with sessions() as db:
        assert await erasure.cancel(db, user_id, NOW)
        await db.commit()
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert [action for action, _ in billing.calls] == ["cancel-renewal"]


async def test_a_deletion_that_cannot_start_alerts_without_logging_the_address(
    sessions, monkeypatch, caplog
):
    async def broken(db, request, now):
        raise RuntimeError("Key (email)=(gone@example.com) failed")

    monkeypatch.setattr(erasure, "_erase_own_data", broken)
    await ask(sessions, await make_user(sessions))
    await erasure.run_once(sessions, AFTER_GRACE + timedelta(hours=25), Bus())
    assert erasure.OVERDUE._value.get() == 1
    assert "could not start" in caplog.text
    assert "gone@example.com" not in caplog.text


async def test_a_restore_does_not_delete_an_account_whose_owner_cancelled(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    async with sessions() as db:
        assert await erasure.cancel(db, user_id, NOW)
        await db.commit()
    entries = await export_ledger(sessions)
    async with sessions() as db:  # the backup still holds it as waiting
        row = await db.get(ErasureRequest, request.id)
        row.status = "scheduled"
        await db.commit()
    await replay_ledger(sessions, entries)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert (await get(sessions, ErasureRequest, request.id)).status == "cancelled"
    assert await get(sessions, User, user_id) is not None


def test_the_routes_cannot_be_switched_on_without_billing():
    with pytest.raises(ValueError, match="billing-service"):
        Settings(ACCOUNT_DATA_ROUTES_ENABLED=True, ERASURE_SERVICES=["user-service"])


async def test_access_ends_when_the_deletion_runs_not_when_it_is_asked(sessions, monkeypatch):
    listed = []

    async def revoke(entry, expires_at):
        listed.append(entry)

    monkeypatch.setattr(erasure, "revoke_entry", revoke)
    user_id = await make_user(sessions)
    async with sessions() as db:
        db.add(AuthSession(sid="s-1", user_id=user_id, device="phone", amr=["pwd"]))
        await db.commit()
    await ask(sessions, user_id)
    await erasure.run_once(sessions, NOW + timedelta(days=13), Bus())
    assert listed == [] and (await get(sessions, AuthSession, "s-1")).ended_at is None

    await erasure.run_once(sessions, AFTER_GRACE, Bus())

    row = await get(sessions, AuthSession, "s-1")
    assert listed == ["sid:s-1"]
    assert row.ended_at is not None and row.device is None and row.amr is None


async def test_completion_needs_every_service_and_tolerates_duplicates(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    for _ in range(2):
        await erasure.record_answer(sessions, answer(request, "user-service"))
    await erasure.record_answer(sessions, answer(request, "other-service", remaining=1))
    await erasure.record_answer(sessions, answer(request, "stranger-service"))
    await erasure.record_answer(sessions, b"not json")
    row = await get(sessions, ErasureRequest, request.id)
    assert row.status == "running" and set(row.answers) == {"auth-service", "user-service"}
    await erasure.record_answer(sessions, answer(request, "other-service"))
    row = await get(sessions, ErasureRequest, request.id)
    assert row.status == "completed" and row.completed_at


async def test_ledger_replay_deletes_a_restored_account_again(sessions):
    user_id = await make_user(sessions)
    await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    ledger = await export_ledger(sessions)
    # "Restore": the account and no request row, as in a backup taken before.
    async with sessions() as db:
        await db.execute(text("DELETE FROM erasure_requests"))
        db.add(User(id=user_id, email="gone@example.com", password_hash="h"))
        await db.commit()
    assert await replay_ledger(sessions, ledger) == 1
    assert await replay_ledger(sessions, ledger) == 1
    await erasure.run_once(sessions, datetime.now(UTC) + timedelta(seconds=1), Bus())
    assert await get(sessions, User, user_id) is None


def client_for(down: set, seen: list):
    erasure.SERVICE_URLS.setdefault("other-service", "http://other-service:8000")

    def reply(request: httpx.Request):
        seen.append(request)
        if request.url.host in down:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {"rows": [request.url.host]}})

    return httpx.AsyncClient(transport=httpx.MockTransport(reply))


async def test_export_reports_a_service_that_is_down_then_completes(sessions):
    user_id = await make_user(sessions)
    down, seen = {"other-service"}, []
    async with client_for(down, seen) as client, sessions() as db:
        row, missing = await erasure.build_export(db, user_id, client)
        await db.commit()
    assert missing == ["other-service"]
    down.clear()
    seen.clear()
    async with client_for(down, seen) as client, sessions() as db:
        row, missing = await erasure.build_export(db, user_id, client)
        await db.commit()
    assert missing == [] and [r.url.host for r in seen] == ["other-service"]
    assert seen[0].url.path == f"/api/v1/internal/privacy-export/{user_id}"
    claims = jwt.decode(
        seen[0].headers["authorization"].removeprefix("Bearer "),
        options={"verify_signature": False},
    )
    assert claims["type"] == "internal" and claims["user_id"] == str(user_id)
    users = row.parts["auth-service"]["users"]
    assert [u["email"] for u in users] == ["gone@example.com"]
    assert "password_hash" not in users[0]
    assert "token_hash" not in row.parts["auth-service"]["refresh_tokens"][0]
    await asyncio.sleep(0)
    await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, DataExport, user_id) is None


def test_every_table_with_personal_data_is_in_the_map():
    handled = {rule.model.__tablename__ for rule in erasure.PRIVACY.rules}
    handled |= {"data_exports", "erasure_requests"}
    personal = {
        table.name
        for table in Base.metadata.tables.values()
        if {"user_id", "email", "ip_address"} & set(table.columns.keys())
    }
    assert personal - handled == set()


# -- the routes over HTTP, with the real database -------------------------------


@pytest_asyncio.fixture
async def api(sessions, monkeypatch):
    from app.api.routes import account
    from app.core.database import get_db
    from app.main import app

    async def database():
        async with sessions() as db:
            yield db

    async def allowed(*_, **__):
        return True

    monkeypatch.setattr(account, "allow", allowed)
    monkeypatch.setattr(settings, "ACCOUNT_DATA_ROUTES_ENABLED", True)
    monkeypatch.setattr(account.PasswordManager, "verify_password", lambda p, _: p == "right")
    app.dependency_overrides[get_db] = database
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        client.app = app
        yield client
    app.dependency_overrides.clear()


def sign_in(api, user_id):
    from app.api.routes.auth import get_current_user

    api.app.dependency_overrides[get_current_user] = lambda: user_id


DELETION = "/api/v1/auth/account/deletion"
EXPORT = "/api/v1/auth/account/export"
DOWNLOAD = EXPORT + "/download"
RIGHT = {"password": "right"}


# covers: auth-service | POST /api/v1/auth/account/deletion | authn
# covers: auth-service | GET /api/v1/auth/account/deletion | authn
# covers: auth-service | DELETE /api/v1/auth/account/deletion | authn
# covers: auth-service | POST /api/v1/auth/account/export | authn
# covers: auth-service | POST /api/v1/auth/account/export/download | authn
async def test_every_account_route_needs_sign_in(api):
    for verb, path in (
        ("POST", DELETION),
        ("GET", DELETION),
        ("DELETE", DELETION),
        ("POST", EXPORT),
        ("POST", DOWNLOAD),
    ):
        response = await api.request(verb, path, json=RIGHT)
        assert response.status_code == 401, (verb, path)


# covers: auth-service | POST /api/v1/auth/account/deletion | contract
# covers: auth-service | GET /api/v1/auth/account/deletion | contract,authz,ratelimit
# covers: auth-service | DELETE /api/v1/auth/account/deletion | contract,authz,ratelimit
async def test_deletion_is_only_ever_the_callers_own(api, sessions):
    mine = await make_user(sessions)
    other = await make_user(sessions, "other@example.com")
    sign_in(api, mine)
    created = await api.post(DELETION, json=RIGHT)
    assert created.status_code == 202
    assert set(created.json()) == {"status", "requested_at", "execute_after"}
    sign_in(api, other)
    for verb in ("GET", "DELETE"):
        response = await api.request(verb, DELETION)
        assert response.status_code == 404 and "detail" in response.json()
    sign_in(api, mine)
    assert (await api.get(DELETION)).json()["status"] == "scheduled"
    assert (await api.delete(DELETION)).status_code == 204
    assert (await api.get(DELETION)).json()["status"] == "cancelled"


# covers: auth-service | POST /api/v1/auth/account/export | contract
# covers: auth-service | POST /api/v1/auth/account/export/download | contract,authz,ratelimit
async def test_export_is_private_and_expires(api, sessions, monkeypatch):
    monkeypatch.setattr(settings, "ERASURE_SERVICES", [])
    mine = await make_user(sessions)
    other = await make_user(sessions, "other@example.com")
    sign_in(api, mine)
    headers = {"Authorization": "Bearer t"}
    created = await api.post(EXPORT, json=RIGHT, headers=headers)
    assert created.status_code == 201 and created.json()["complete"] is True
    assert (await api.post(DOWNLOAD, json={"password": "wrong"})).status_code == 401
    assert (await api.get(EXPORT)).status_code == 405  # a session alone reads nothing
    body = (await api.post(DOWNLOAD, json=RIGHT)).json()
    assert body["services"]["auth-service"]["users"][0]["email"] == "gone@example.com"
    sign_in(api, other)
    assert (await api.post(DOWNLOAD, json=RIGHT)).status_code == 404
    sign_in(api, mine)
    async with sessions() as db:
        await db.execute(text("UPDATE data_exports SET expires_at = now() - interval '1 s'"))
        await db.commit()
    assert (await api.post(DOWNLOAD, json=RIGHT)).status_code == 404


# covers: auth-service | POST /api/v1/auth/account/deletion | fuzz,authz,ratelimit
# covers: auth-service | POST /api/v1/auth/account/export | fuzz,authz,ratelimit
async def test_password_routes_refuse_bad_input_and_too_many_tries(api, sessions, monkeypatch):
    from app.api.routes import account

    sign_in(api, await make_user(sessions))
    headers = {"Authorization": "Bearer t"}
    for path in (DELETION, EXPORT, DOWNLOAD):
        for body in (None, [], {"password": 5}, {"mfa_code": "1"}):
            response = await api.post(path, json=body, headers=headers)
            assert response.status_code == 422, (path, body)
        wrong = await api.post(path, json={"password": "wrong"}, headers=headers)
        assert wrong.status_code == 401

    async def limited(*_, **__):
        return False

    monkeypatch.setattr(account, "allow", limited)
    for path in (DELETION, EXPORT, DOWNLOAD):
        assert (await api.post(path, json=RIGHT, headers=headers)).status_code == 429
    assert await count(sessions, ErasureRequest) == 0


# covers: auth-service | GET /api/v1/auth/account/deletion | fuzz
# covers: auth-service | DELETE /api/v1/auth/account/deletion | fuzz
# covers: auth-service | POST /api/v1/auth/account/export/download | fuzz
async def test_routes_without_a_body_ignore_junk(api, sessions):
    sign_in(api, await make_user(sessions))
    for verb, path in (("GET", DELETION), ("DELETE", DELETION)):
        response = await api.request(
            verb, path + "?user_id=1%27%20OR%201=1&x=%00", content=b"\xff{not json"
        )
        assert response.status_code == 404, (verb, path, response.text)


async def test_nothing_can_be_started_while_the_routes_are_off(api, sessions, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNT_DATA_ROUTES_ENABLED", False)
    sign_in(api, await make_user(sessions))
    for path in (DELETION, EXPORT, DOWNLOAD):
        response = await api.post(path, json=RIGHT, headers={"Authorization": "Bearer t"})
        assert response.status_code == 503, path
    assert await count(sessions, ErasureRequest) == 0
