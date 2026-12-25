"""Viewing profiles on real PostgreSQL: limits, races, the PIN and who may change what."""

import asyncio
import importlib.util
import os
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes import get_current_user_id
from app.core import billing
from app.core.database import get_db_session
from app.core.event_consumer import _provision_profile
from app.main import app
from app.models import (
    AccountPin,
    AdultEvidence,
    Base,
    GuardianDeclaration,
    ViewingProfile,
)
from app.security.manager import PasswordManager, TokenManager

SERVICE_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "migration_checks", SERVICE_DIR.parents[1] / "scripts" / "migration_checks.py"
)
mc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mc
_spec.loader.exec_module(mc)

BASE = "/api/v1/viewing-profiles"
PIN = "4821"


@pytest.fixture(scope="module")
def admin_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:15") as pg:
        yield pg.get_connection_url()


@pytest.fixture
def database(admin_url):
    with mc.scratch_database(admin_url) as url:
        yield url


@pytest.fixture
async def sessions(database):
    engine = create_async_engine(database, pool_size=20)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def account():
    return uuid4()


@pytest.fixture
def paid():
    with patch(
        "app.api.routes.viewing_profiles.has_paid_plan", new=AsyncMock(return_value=True)
    ) as check:
        yield check


@pytest.fixture
async def client(sessions, account, monkeypatch):
    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db_session] = db
    app.dependency_overrides[get_current_user_id] = lambda: account
    # Cheap hashes keep the suite quick; the production cost has its own test.
    hash_at_full_cost = PasswordManager.hash_password
    monkeypatch.setattr(
        PasswordManager, "hash_password", lambda password: hash_at_full_cost(password, rounds=4)
    )
    transport = ASGITransport(app=app)
    headers = {"Authorization": "Bearer access", "X-Viewer-Country": "GB"}
    async with AsyncClient(
        transport=transport, base_url="http://localhost", headers=headers
    ) as http:
        yield http
    app.dependency_overrides.clear()


def born(age: int) -> str:
    """A birth month giving exactly ``age``: this month, the year before."""
    today = datetime.now(UTC).date()
    return f"{today.year - age - 1}-{today.month:02d}"


def teen(age: int = 14, **extra) -> dict:
    return {
        "kind": "teen",
        "name": "Sam",
        "birth_month": born(age),
        "guardian_declaration_version": "1",
        **extra,
    }


def with_pin(pin: str = PIN) -> dict:
    return {"X-Account-Pin": pin}


async def set_pin(client) -> None:
    assert (await client.put(f"{BASE}/pin", json={"pin": PIN})).status_code == 204


async def profiles(client) -> list[dict]:
    return (await client.get(BASE)).json()["profiles"]


async def make_teen(client, age: int = 14) -> dict:
    await set_pin(client)
    response = await client.post(BASE, json=teen(age), headers=with_pin())
    assert response.status_code == 201, response.text
    return response.json()


async def stored(sessions, profile_id) -> ViewingProfile:
    async with sessions() as session:
        return await session.get(ViewingProfile, UUID(profile_id))


async def test_an_account_starts_with_one_adult_profile(client):
    await asyncio.gather(*(client.get(BASE) for _ in range(6)))

    listed = await profiles(client)

    assert [(p["kind"], p["max_age"], p["status"]) for p in listed] == [("adult", 18, "active")]


async def test_a_second_adult_profile_works(client):
    response = await client.post(BASE, json={"kind": "adult", "name": "Alex"})

    assert response.status_code == 201
    assert len(await profiles(client)) == 2


async def test_parallel_creation_cannot_exceed_five(client, sessions, account):
    await profiles(client)

    answers = await asyncio.gather(
        *(client.post(BASE, json={"kind": "adult", "name": f"p{n}"}) for n in range(12))
    )

    assert sorted(r.status_code for r in answers) == [201] * 4 + [409] * 8
    async with sessions() as session:
        count = select(func.count(ViewingProfile.id)).where(
            ViewingProfile.account_user_id == account
        )
        assert (await session.execute(count)).scalar_one() == 5


@pytest.mark.parametrize(
    "extra",
    [{"max_age": 18}, {"profile_id": str(uuid4())}, {"age_limit": 18}, {"status": "active"}],
)
async def test_server_owned_fields_are_refused(client, paid, extra):
    await set_pin(client)

    response = await client.post(BASE, json=teen(13, **extra), headers=with_pin())

    assert response.status_code == 422
    assert len(await profiles(client)) == 1


async def test_a_kind_or_age_in_a_header_or_patch_changes_nothing(client, paid):
    child = await make_teen(client, 13)
    headers = {**with_pin(), "X-Max-Age": "18", "X-Profile-Kind": "adult"}

    renamed = await client.patch(f"{BASE}/{child['id']}", json={"name": "S"}, headers=headers)
    forged = await client.patch(f"{BASE}/{child['id']}", json={"kind": "adult"}, headers=with_pin())

    assert (renamed.json()["kind"], renamed.json()["max_age"]) == ("teen", 13)
    assert forged.status_code == 422


@pytest.mark.parametrize("age,expected", [(12, 422), (13, 201), (17, 201), (18, 422)])
async def test_a_teen_profile_is_for_13_to_17(client, paid, age, expected):
    await set_pin(client)

    response = await client.post(BASE, json=teen(age), headers=with_pin())

    assert response.status_code == expected
    if expected == 201:
        assert response.json()["max_age"] == age


async def test_a_teen_profile_needs_a_pin_first(client, paid):
    response = await client.post(BASE, json=teen())

    assert response.status_code == 409


async def test_a_teen_profile_needs_a_paid_plan(client, paid):
    paid.return_value = False
    await set_pin(client)

    response = await client.post(BASE, json=teen(), headers=with_pin())

    assert response.status_code == 402
    assert len(await profiles(client)) == 1


async def test_a_teen_profile_records_the_declaration(client, paid, sessions, account):
    await set_pin(client)
    missing = await client.post(
        BASE, json=teen(guardian_declaration_version=None), headers=with_pin()
    )

    child = (await client.post(BASE, json=teen(), headers=with_pin())).json()

    assert missing.status_code == 422
    async with sessions() as session:
        declaration = (await session.execute(select(GuardianDeclaration))).scalar_one()
        assert (str(declaration.profile_id), declaration.country) == (child["id"], "GB")
        assert declaration.account_user_id == account


@pytest.mark.parametrize("country", ["", "BR", "XX1"])
async def test_no_teen_profile_where_the_country_is_unknown_or_closed(client, paid, country):
    await set_pin(client)

    response = await client.post(
        BASE, json=teen(), headers={**with_pin(), "X-Viewer-Country": country}
    )

    assert response.status_code == 403


async def test_changes_need_the_pin_once_one_is_set(client, paid):
    child = await make_teen(client)
    requests = [
        ("POST", BASE, {"kind": "adult", "name": "x"}),
        ("PATCH", f"{BASE}/{child['id']}", {"age_limit": 7}),
        ("DELETE", f"{BASE}/{child['id']}", None),
        ("POST", f"{BASE}/{child['id']}/lock", None),
        ("POST", f"{BASE}/{child['id']}/unlock", None),
        ("POST", f"{BASE}/{child['id']}/convert-to-adult", None),
        ("PUT", f"{BASE}/pin", {"pin": "0000"}),
        ("DELETE", f"{BASE}/pin", None),
    ]

    for method, path, body in requests:
        without = await client.request(method, path, json=body)
        wrong = await client.request(method, path, json=body, headers=with_pin("0000"))
        assert (without.status_code, wrong.status_code) in ((403, 403), (403, 429)), path


async def test_the_pin_is_stored_as_a_slow_hash(client, sessions, account):
    await set_pin(client)

    async with sessions() as session:
        row = await session.get(AccountPin, account)
    assert row.pin_hash.startswith("$2b$") and PIN not in row.pin_hash


def test_the_production_pin_hash_cost_is_high():
    from app.core.settings import settings

    assert settings.PASSWORD_BCRYPT_ROUNDS >= 12


async def test_five_wrong_pins_lock_out_even_the_right_one(client, paid, sessions, account):
    await set_pin(client)
    guess = {"kind": "adult", "name": "x"}

    for _ in range(5):
        assert (await client.post(BASE, json=guess, headers=with_pin("0000"))).status_code == 403
    locked = await client.post(BASE, json=guess, headers=with_pin())
    async with sessions() as session:
        row = await session.get(AccountPin, account)
        row.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    after = await client.post(BASE, json=guess, headers=with_pin())

    assert (locked.status_code, after.status_code) == (429, 201)
    assert int(locked.headers["Retry-After"]) > 0


async def test_parallel_guesses_cannot_exceed_the_limit(client):
    await set_pin(client)
    checked = []
    verify = PasswordManager.verify_password

    def counting(pin, pin_hash):
        checked.append(pin)
        return verify(pin, pin_hash)

    with patch.object(PasswordManager, "verify_password", side_effect=counting):
        answers = await asyncio.gather(
            *(client.delete(f"{BASE}/pin", headers=with_pin(f"{n:04d}")) for n in range(20))
        )

    assert len(checked) == 5
    assert sorted(r.status_code for r in answers) == [403] * 5 + [429] * 15


async def test_the_pin_stays_while_a_teen_profile_exists(client, paid):
    child = await make_teen(client)

    kept = await client.delete(f"{BASE}/pin", headers=with_pin())
    await client.delete(f"{BASE}/{child['id']}", headers=with_pin())
    removed = await client.delete(f"{BASE}/pin", headers=with_pin())

    assert (kept.status_code, removed.status_code) == (409, 204)


@pytest.mark.parametrize(
    "grant,expected",
    [
        ({"sub": "me", "av": 2}, 204),
        ({"sub": "someone-else", "av": 2}, 403),
        ({"sub": "me", "av": 1}, 403),
        (None, 403),
    ],
)
async def test_a_fresh_sign_in_replaces_the_pin(client, account, grant, expected):
    await set_pin(client)
    if grant and grant["sub"] == "me":
        grant = {**grant, "sub": str(account)}

    async def verify(token, token_type="access"):
        return grant if token_type == "account_step_up" else {"sub": str(account), "av": 2}

    with patch.object(TokenManager, "verify_token", side_effect=verify):
        response = await client.put(
            f"{BASE}/pin", json={"pin": "9999"}, headers={"X-Account-Reauth": "grant"}
        )

    assert response.status_code == expected


async def test_another_accounts_profile_does_not_exist(client, sessions):
    async with sessions() as session:
        theirs = ViewingProfile(account_user_id=uuid4(), slot=1, kind="adult", name="t")
        session.add(theirs)
        await session.commit()
    path = f"{BASE}/{theirs.id}"

    for method, url, body in [
        ("PATCH", path, {"name": "mine"}),
        ("DELETE", path, None),
        ("POST", f"{path}/lock", None),
        ("POST", f"{path}/unlock", None),
        ("POST", f"{path}/convert-to-adult", None),
    ]:
        assert (await client.request(method, url, json=body)).status_code == 404, url
    assert (await stored(sessions, str(theirs.id))).name == "t"


async def test_a_limit_can_be_lowered_but_never_above_the_age(client, paid, sessions):
    child = await make_teen(client, 15)
    path = f"{BASE}/{child['id']}"

    lowered = await client.patch(path, json={"age_limit": 13}, headers=with_pin())
    above = await client.patch(path, json={"age_limit": 16}, headers=with_pin())

    assert (lowered.json()["max_age"], above.status_code) == (13, 422)
    assert (await stored(sessions, child["id"])).token_version == 1


async def test_lock_unlock_and_a_new_pin_end_old_tokens(client, paid, sessions):
    child = await make_teen(client)
    path = f"{BASE}/{child['id']}"

    locked = await client.post(f"{path}/lock", headers=with_pin())
    await client.post(f"{path}/unlock", headers=with_pin())
    await client.put(f"{BASE}/pin", json={"pin": "1357"}, headers=with_pin())

    assert locked.json()["status"] == "locked"
    assert (await stored(sessions, child["id"])).token_version == 3


async def test_deleting_clears_the_profile_and_frees_its_place(client, paid, sessions):
    child = await make_teen(client)

    response = await client.delete(f"{BASE}/{child['id']}", headers=with_pin())

    row = await stored(sessions, child["id"])
    assert response.status_code == 204
    assert (row.status, row.slot, row.name, row.birth_year, row.birth_month) == (
        "deleted",
        None,
        "",
        None,
        None,
    )
    assert row.token_version == 1
    assert len(await profiles(client)) == 1
    async with sessions() as session:
        declaration = (await session.execute(select(GuardianDeclaration))).scalar_one()
        assert declaration.withdrawn_at is not None


@pytest.mark.parametrize("action", ["delete", "lock"])
async def test_the_last_adult_profile_stays_usable(client, action):
    (adult,) = await profiles(client)
    path = f"{BASE}/{adult['id']}"

    if action == "delete":
        response = await client.delete(path)
    else:
        response = await client.post(f"{path}/lock")

    assert response.status_code == 409


async def test_indian_teen_profiles_lock_when_the_identity_check_starts(client, paid):
    await set_pin(client)
    india = {**with_pin(), "X-Viewer-Country": "IN"}
    with patch("app.services.viewing.today_utc", return_value=date(2027, 5, 12)):
        child = (await client.post(BASE, json=teen(), headers=india)).json()
        before = await profiles(client)

    with patch("app.services.viewing.today_utc", return_value=date(2027, 5, 13)):
        after = (await profiles(client))[1]
        unlock = await client.post(f"{BASE}/{child['id']}/unlock", headers=india)
        another = await client.post(BASE, json=teen(), headers=india)

    assert before[1]["status"] == "active"
    assert (after["status"], after["id_check_required"]) == ("locked", True)
    assert (unlock.status_code, another.status_code) == (403, 403)


async def test_a_teen_who_turned_18_can_be_confirmed_as_an_adult(client, paid, sessions):
    child = await make_teen(client, 17)
    path = f"{BASE}/{child['id']}/convert-to-adult"
    early = await client.post(path, headers=with_pin())
    today = datetime.now(UTC).date()

    with patch(
        "wildframe_compliance.ages.today_utc",
        return_value=today.replace(day=1, year=today.year + 2),
    ):
        waiting = (await profiles(client))[1]
        converted = await client.post(path, headers=with_pin())

    assert early.status_code == 409
    assert (waiting["needs_adult_confirmation"], waiting["max_age"]) == (True, 17)
    assert (converted.json()["kind"], converted.json()["max_age"]) == ("adult", 18)
    row = await stored(sessions, child["id"])
    assert (row.birth_year, row.token_version) == (None, 1)


async def test_sign_up_creates_the_profile_and_the_declaration_once(sessions):
    user_id = str(uuid4())

    for _ in range(2):
        await _provision_profile(sessions, user_id, adult_declared=True, country="GB")

    async with sessions() as session:
        assert (await session.execute(select(func.count(ViewingProfile.id)))).scalar_one() == 1
        evidence = (await session.execute(select(AdultEvidence))).scalar_one()
        assert (evidence.method, evidence.country) == ("self_declared", "GB")


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, {"tier": "svod", "is_active": True}, True),
        (200, {"tier": "svod", "is_active": False}, False),
        (200, {"tier": "avod", "is_active": True}, False),
        (404, {}, False),
        (500, {}, None),
        (200, {}, None),
    ],
)
async def test_only_a_live_paid_plan_counts(status, body, expected):
    real = httpx._client.AsyncClient  # conftest replaces httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    with patch("httpx.AsyncClient", lambda **kwargs: real(transport=transport)):
        if expected is None:
            with pytest.raises(billing.HTTPException) as refused:
                await billing.has_paid_plan(uuid4(), "Bearer t")
            assert refused.value.status_code == 503
        else:
            assert await billing.has_paid_plan(uuid4(), "Bearer t") is expected


def test_the_migration_gives_each_existing_account_one_adult_profile(database):
    async def run(*statements):
        engine = create_async_engine(database)
        try:
            async with engine.begin() as conn:
                return [await conn.execute(text(s)) for s in statements][-1].fetchall()
        finally:
            await engine.dispose()

    def upgrade(to):
        done = mc.alembic(SERVICE_DIR, database, "upgrade", to)
        assert done.returncode == 0, done.stderr

    upgrade("0001")
    asyncio.run(
        run(
            "INSERT INTO user_profiles (id, user_id, bio, language, public_profile,"
            " newsletter_subscribed, marketing_emails, completed_onboarding,"
            " profile_completeness, is_active, created_at, updated_at) VALUES"
            " (gen_random_uuid(), '11111111-1111-1111-1111-111111111111', '', 'en', false,"
            " false, false, false, 0, true, now(), now())",
            "INSERT INTO user_devices (id, user_id, device_id, device_name, device_type,"
            " is_active, is_trusted, can_stream, can_download, registration_date, created_at,"
            " updated_at) SELECT gen_random_uuid(), u::uuid, u, 'd', 'tv', true, false, true,"
            " false, now(), now(), now() FROM (VALUES"
            " ('11111111-1111-1111-1111-111111111111'),"
            " ('22222222-2222-2222-2222-222222222222')) AS v(u)",
            "SELECT 1",
        )
    )
    upgrade("head")

    rows = asyncio.run(
        run("SELECT left(account_user_id::text, 1), kind, slot FROM viewing_profiles ORDER BY 1")
    )
    assert [tuple(r) for r in rows] == [("1", "adult", 1), ("2", "adult", 1)]
