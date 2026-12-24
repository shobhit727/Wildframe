"""A title is shown and played only where, and while, a licence covers it."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.routes import get_admin_identity, get_content_service, get_optional_viewer, router
from app.api.routes import rights as rights_routes
from app.core.database import get_db
from app.core.settings import settings
from app.models import ContentStatus, ContentType
from app.models.rights import Base, RightsHolder, TerritorialLicense
from app.repositories import ContentRepository
from app.services import ContentService

NOW = datetime.now(UTC)
DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def enforced(monkeypatch):
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", True)


@pytest_asyncio.fixture(autouse=True)
async def rights_tables(db_session):
    """The rights tables have their own metadata, which db_session does not create."""
    async with db_session.bind.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await db_session.execute(text("TRUNCATE territorial_licenses, rights_holders"))
    await db_session.commit()


def _app(session):
    app = FastAPI()
    app.include_router(router)
    app.include_router(rights_routes.router, prefix=router.prefix)
    app.include_router(rights_routes.public_router, prefix=router.prefix)

    async def db():
        yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_content_service] = lambda: ContentService(session)
    return app


@pytest_asyncio.fixture
async def api(db_session):
    async with AsyncClient(
        transport=ASGITransport(app=_app(db_session)), base_url="http://test"
    ) as client:
        yield client


async def _title(session, slug, *licences):
    repo = ContentRepository(session)
    content = await repo.create(
        title=slug, slug=slug, description="d", content_type=ContentType.MOVIE
    )
    content.status = ContentStatus.PUBLISHED
    holder = RightsHolder(name="Studio", type="studio")
    session.add(holder)
    await session.flush()
    for territory, start, end in licences:
        session.add(
            TerritorialLicense(
                content_id=content.id,
                rights_holder_id=holder.id,
                territory=territory,
                avail_start=start,
                avail_end=end,
            )
        )
    await session.commit()
    return content


def _in(country):
    return {"X-Viewer-Country": country}


async def _listed(api, path, country):
    return {c["slug"] for c in (await api.get(path, headers=_in(country))).json()}


@pytest.mark.parametrize("path", ["/api/v1/content", "/api/v1/content/trending"])
async def test_lists_show_only_what_is_licensed_here_and_now(api, db_session, path):
    await _title(db_session, "india", ("IN", NOW - DAY, NOW + DAY))
    await _title(db_session, "anywhere", ("GLOBAL", NOW - DAY, NOW + DAY))
    await _title(db_session, "later", ("IN", NOW + DAY, NOW + 2 * DAY))
    await _title(db_session, "ended", ("IN", NOW - 2 * DAY, NOW - DAY))
    await _title(db_session, "unlicensed")
    assert await _listed(api, path, "IN") == {"india", "anywhere"}
    assert await _listed(api, path, "US") == {"anywhere"}


async def test_enforcement_off_hides_nothing(api, db_session, monkeypatch):
    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", False)
    title = await _title(db_session, "unlicensed")
    assert await _listed(api, "/api/v1/content", "IN") == {"unlicensed"}
    assert (await api.get(f"/api/v1/content/{title.id}", headers=_in("IN"))).status_code == 200
    answer = await api.get(f"/api/v1/content/{title.id}/availability")
    assert answer.json() == {"available": True, "available_until": None}
    assert settings.__class__.model_fields["TITLE_LICENCE_ENFORCEMENT"].default is False


async def test_a_title_licensed_for_one_country_is_absent_elsewhere(api, db_session):
    title = await _title(db_session, "india", ("IN", NOW - DAY, NOW + DAY))
    for suffix in ("", "/seasons", "/cast", "/ratings", "/recommendations"):
        url = f"/api/v1/content/{title.id}{suffix}"
        assert (await api.get(url, headers=_in("IN"))).status_code == 200, suffix
        assert (await api.get(url, headers=_in("US"))).status_code == 404, suffix


async def test_admins_still_see_unlicensed_titles(db_session):
    title = await _title(db_session, "unlicensed")
    app = _app(db_session)
    app.dependency_overrides[get_optional_viewer] = lambda: (uuid4(), True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        assert (await api.get(f"/api/v1/content/{title.id}", headers=_in("IN"))).status_code == 200
        assert await _listed(api, "/api/v1/content", "IN") == {"unlicensed"}


async def _availability(api, content_id, country):
    query = f"?country={country}" if country else ""
    return (await api.get(f"/api/v1/content/{content_id}/availability{query}")).json()


async def test_availability_follows_the_window(api, db_session, monkeypatch):
    end = NOW + timedelta(minutes=10)
    title = await _title(db_session, "t", ("IN", NOW - DAY, end))
    assert await _availability(api, title.id, "IN") == {
        "available": True,
        "available_until": end.isoformat().replace("+00:00", "Z"),
    }
    closed = {"available": False, "available_until": None}
    assert await _availability(api, title.id, "US") == closed
    assert await _availability(api, title.id, None) == closed
    # The same question after the licence has ended, and before it starts.
    for moment in (end + timedelta(seconds=1), NOW - 2 * DAY):
        monkeypatch.setattr("app.core.licensing.utcnow", lambda moment=moment: moment)
        assert await _availability(api, title.id, "IN") == closed


async def test_availability_runs_on_through_back_to_back_licences(api, db_session):
    title = await _title(
        db_session,
        "t",
        ("IN", NOW - DAY, NOW + DAY),
        ("IN", NOW + DAY, NOW + 2 * DAY),
        ("IN", NOW + 3 * DAY, NOW + 4 * DAY),
    )
    until = (await _availability(api, title.id, "IN"))["available_until"]
    assert datetime.fromisoformat(until) == NOW + 2 * DAY


async def test_batch_answer_for_search(api, db_session):
    here = await _title(db_session, "here", ("IN", NOW - DAY, NOW + DAY))
    there = await _title(db_session, "there", ("US", NOW - DAY, NOW + DAY))
    params = {"country": "IN", "content_id": [str(here.id), str(there.id)]}
    response = await api.get("/api/v1/availability", params=params)
    assert response.json() == {"available": [str(here.id)]}


async def test_the_application_serves_the_rights_routes():
    from app.main import create_app

    paths = create_app().openapi()["paths"]
    assert "/api/v1/rights/licenses" in paths
    assert "/api/v1/content/{content_id}/availability" in paths


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/rights/holders"),
        ("get", "/api/v1/rights/holders"),
        ("post", "/api/v1/rights/licenses"),
        ("get", "/api/v1/rights/licenses"),
        ("put", f"/api/v1/rights/licenses/{uuid4()}"),
        ("delete", f"/api/v1/rights/licenses/{uuid4()}"),
        ("get", "/api/v1/rights/unlicensed"),
    ],
)
async def test_rights_routes_need_an_admin(api, method, path):
    assert (await api.request(method.upper(), path, json={})).status_code == 401


@pytest_asyncio.fixture
async def admin(db_session):
    app = _app(db_session)
    app.dependency_overrides[get_admin_identity] = lambda: "admin"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_an_admin_manages_licences_and_reads_the_report(admin, db_session):
    title = await _title(db_session, "new")
    missing = (await admin.get("/api/v1/rights/unlicensed")).json()
    assert [t["slug"] for t in missing] == ["new"]

    holder = (
        await admin.post("/api/v1/rights/holders", json={"name": "S", "type": "studio"})
    ).json()
    body = {
        "content_id": str(title.id),
        "rights_holder_id": holder["id"],
        "territory": "in",
        "avail_start": (NOW - DAY).isoformat(),
        "avail_end": (NOW + DAY).isoformat(),
    }
    created = await admin.post("/api/v1/rights/licenses", json=body)
    assert created.status_code == 201 and created.json()["territory"] == "IN"
    assert (await admin.get("/api/v1/rights/unlicensed")).json() == []

    url = f"/api/v1/rights/licenses/{created.json()['id']}"
    ended = {"avail_start": body["avail_start"], "avail_end": (NOW - timedelta(1 / 24)).isoformat()}
    assert (await admin.put(url, json=ended)).status_code == 200
    assert [t["slug"] for t in (await admin.get("/api/v1/rights/unlicensed")).json()] == ["new"]
    assert (await admin.delete(url)).status_code == 204
    listed = await admin.get(f"/api/v1/rights/licenses?content_id={title.id}")
    assert listed.json() == []


@pytest.mark.parametrize(
    "change",
    [
        {"territory": "EU"},
        {"territory": "UK"},
        {"territory": "IND"},
        {"avail_end": (NOW - 2 * DAY).isoformat()},
        {"avail_start": "2026-01-01T00:00:00"},
        {"content_id": str(uuid4())},
    ],
)
async def test_bad_licences_are_refused(admin, db_session, change):
    title = await _title(db_session, "t")
    holder = (
        await admin.post("/api/v1/rights/holders", json={"name": "S", "type": "studio"})
    ).json()
    body = {
        "content_id": str(title.id),
        "rights_holder_id": holder["id"],
        "territory": "IN",
        "avail_start": (NOW - DAY).isoformat(),
        "avail_end": (NOW + DAY).isoformat(),
    } | change
    assert (await admin.post("/api/v1/rights/licenses", json=body)).status_code in (404, 422)
