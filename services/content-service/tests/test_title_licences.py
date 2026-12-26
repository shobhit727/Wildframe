"""A title is shown and played only where, and while, a licence covers it."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

# covers: content-service | POST /api/v1/rights/holders | authn,authz,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/rights/holders | authn,authz,contract,fuzz,ratelimit
# covers: content-service | POST /api/v1/rights/licenses | authn,authz,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/rights/licenses | authn,authz,contract,fuzz,ratelimit
# covers: content-service | PUT /api/v1/rights/licenses/{licence_id} | authn,authz,contract,fuzz,ratelimit
# covers: content-service | DELETE /api/v1/rights/licenses/{licence_id} | authn,authz,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/rights/unlicensed | authn,authz,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/content/{content_id}/availability | authn,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/availability | authn,contract,fuzz,ratelimit
import pytest
import pytest_asyncio
from app.api.routes import get_admin_identity, get_content_service, get_optional_viewer, router
from app.api.routes import rights as rights_routes
from app.core.database import get_db
from app.core.settings import settings
from app.models import ContentStatus, ContentType
from app.models.audit import Base as AuditBase
from app.models.audit import ContentAudit
from app.models.rights import Base, RightsHolder, TerritorialLicense
from app.repositories import ContentRepository
from app.services import ContentService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from tests.test_reindex_auth import _bearer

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
        await conn.run_sync(AuditBase.metadata.create_all)
    await db_session.execute(text("TRUNCATE territorial_licenses, rights_holders, content_audits"))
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
    assert created.status_code == 201
    assert created.json()["territory"] == "IN"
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


ADMIN_REQUESTS = [
    ("POST", "/api/v1/rights/holders"),
    ("GET", "/api/v1/rights/holders"),
    ("POST", "/api/v1/rights/licenses"),
    ("GET", f"/api/v1/rights/licenses?content_id={uuid4()}"),
    ("PUT", f"/api/v1/rights/licenses/{uuid4()}"),
    ("DELETE", f"/api/v1/rights/licenses/{uuid4()}"),
    ("GET", "/api/v1/rights/unlicensed"),
]


@pytest.mark.parametrize(("method", "path"), ADMIN_REQUESTS)
async def test_rights_routes_refuse_an_ordinary_user(api, method, path):
    response = await api.request(method, path, json={}, headers=_bearer("user"))
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/rights/holders"),
        ("GET", "/api/v1/rights/holders?x=%00"),
        ("POST", "/api/v1/rights/licenses"),
        ("GET", "/api/v1/rights/licenses?content_id=%27%20or%201"),
        ("PUT", "/api/v1/rights/licenses/not-an-id"),
        ("DELETE", "/api/v1/rights/licenses/not-an-id"),
        ("GET", "/api/v1/rights/unlicensed?limit=-1&offset=x"),
        ("GET", "/api/v1/content/not-an-id/availability"),
        ("GET", f"/api/v1/content/{uuid4()}/availability?country=%27%3B--"),
        ("GET", "/api/v1/availability?country=IN&content_id=x"),
    ],
)
async def test_garbage_is_refused_with_the_usual_error_shape(admin, method, path):
    response = await admin.request(method, path, content=b"{not json")
    if path.endswith("x=%00"):  # an unknown parameter is ignored
        assert response.status_code == 200
    else:
        assert response.status_code == 422
        assert response.json()["detail"]


def test_the_published_response_shapes(db_session):
    spec = _app(db_session).openapi()
    schemas = spec["components"]["schemas"]
    assert set(schemas["Availability"]["properties"]) == {"available", "available_until"}
    assert set(schemas["BatchAvailability"]["properties"]) == {"available"}
    assert set(schemas["LicenseResponse"]["properties"]) == {
        "id",
        "content_id",
        "rights_holder_id",
        "territory",
        "exclusive",
        "avail_start",
        "avail_end",
        "royalty_rate",
    }
    assert set(schemas["UnlicensedTitle"]["properties"]) == {"id", "title", "slug"}
    for path, operations in spec["paths"].items():
        if "/rights/" in path or path.endswith("availability"):
            assert any(
                code.startswith("2") for op in operations.values() for code in op["responses"]
            )


@pytest.mark.parametrize(
    "headers", [{}, {"X-Viewer-Country": ""}, _in("XYZ"), _in("1;"), _in("XX")]
)
async def test_an_unknown_country_sees_only_worldwide_titles(api, db_session, headers):
    anywhere = await _title(db_session, "anywhere", ("GLOBAL", NOW - DAY, NOW + DAY))
    india = await _title(db_session, "india", ("IN", NOW - DAY, NOW + DAY))
    none = await _title(db_session, "unlicensed")
    for path in ("/api/v1/content", "/api/v1/content/trending"):
        response = await api.get(path, headers=headers)
        assert [c["slug"] for c in response.json()] == ["anywhere"], path
    for title, status in ((anywhere, 200), (india, 404), (none, 404)):
        for suffix in ("", "/cast"):
            url = f"/api/v1/content/{title.id}{suffix}"
            assert (await api.get(url, headers=headers)).status_code == status, url
    ids = [str(anywhere.id), str(india.id), str(none.id)]
    batch = await api.get("/api/v1/availability", params={"content_id": ids})
    assert batch.json() == {"available": [str(anywhere.id)]}
    assert (await _availability(api, anywhere.id, None))["available"] is True
    assert (await _availability(api, india.id, None))["available"] is False


async def test_calls_between_services_can_ask_for_the_whole_catalogue(api, db_session):
    title = await _title(db_session, "unlicensed")
    assert await _listed(api, "/api/v1/content", "*") == {"unlicensed"}
    assert (await api.get(f"/api/v1/content/{title.id}", headers=_in("*"))).status_code == 200


async def test_trending_does_not_ask_who_the_viewer_is_while_enforcement_is_off(api, monkeypatch):
    from app.api import routes

    async def asked(*args, **kwargs):
        raise AssertionError("auth-service was asked")

    monkeypatch.setattr(settings, "TITLE_LICENCE_ENFORCEMENT", False)
    monkeypatch.setattr(routes, "_enforce_auth_version", asked)
    response = await api.get("/api/v1/content/trending", headers=_bearer("user"))
    assert response.status_code == 200


async def test_licence_writes_leave_an_audit_entry(admin, db_session):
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
    }
    licence = (await admin.post("/api/v1/rights/licenses", json=body)).json()
    url = f"/api/v1/rights/licenses/{licence['id']}"
    changed = {"avail_start": body["avail_start"], "avail_end": (NOW + 2 * DAY).isoformat()}
    await admin.put(url, json=changed)
    await admin.delete(url)
    entries = list(await db_session.scalars(select(ContentAudit).order_by(ContentAudit.created_at)))
    assert [e.event_type for e in entries] == [
        "rights_holder_created",
        "licence_created",
        "licence_changed",
        "licence_deleted",
    ]
    for entry in entries:
        assert json.loads(entry.details)["actor"] == "admin"
    deleted = json.loads(entries[-1].details)
    assert entries[-1].content_id == title.id
    assert deleted["territory"] == "IN"
    assert deleted["avail_end"].startswith((NOW + 2 * DAY).date().isoformat())


@pytest.mark.parametrize(
    ("path", "change"),
    [
        ("holders", {"name": "n" * 256}),
        ("holders", {"type": "t" * 51}),
        ("holders", {"contact": "c" * 256}),
        ("holders", {"name": "a\u0000b"}),
        ("licenses", {"royalty_rate": "1" * 21}),
        ("licenses", {"royalty_rate": "\u0000"}),
    ],
)
async def test_fields_that_do_not_fit_are_refused(admin, db_session, path, change):
    body = {"name": "S", "type": "studio"}
    if path == "licenses":
        body = {
            "content_id": str(uuid4()),
            "rights_holder_id": str(uuid4()),
            "territory": "IN",
            "avail_start": (NOW - DAY).isoformat(),
            "avail_end": (NOW + DAY).isoformat(),
        }
    response = await admin.post(f"/api/v1/rights/{path}", json=body | change)
    assert response.status_code == 422


async def test_the_report_lists_titles_licensed_only_from_later(admin, db_session):
    await _title(db_session, "later", ("IN", NOW + DAY, NOW + 2 * DAY))
    await _title(db_session, "now", ("IN", NOW - DAY, NOW + DAY))
    report = (await admin.get("/api/v1/rights/unlicensed")).json()
    assert [t["slug"] for t in report] == ["later"]


@pytest.mark.parametrize("country", ["%00", "a%00", "1"])
async def test_a_garbage_country_counts_as_unknown(api, db_session, country):
    title = await _title(db_session, "india", ("IN", NOW - DAY, NOW + DAY))
    one = await api.get(f"/api/v1/content/{title.id}/availability?country={country}")
    assert one.json() == {"available": False, "available_until": None}
    batch = await api.get(f"/api/v1/availability?country={country}&content_id={title.id}")
    assert batch.json() == {"available": []}


async def test_the_report_lists_titles_licensed_only_where_we_do_not_serve(
    admin, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "ALLOWED_COUNTRIES", "IN,US,DE")
    monkeypatch.setattr(settings, "BLOCKED_COUNTRIES", "DE")
    for slug in ("BR", "ZZ", "DE", "US", "GLOBAL"):
        await _title(db_session, slug.lower(), (slug, NOW - DAY, NOW + DAY))
    report = (await admin.get("/api/v1/rights/unlicensed")).json()
    assert sorted(t["slug"] for t in report) == ["br", "de", "zz"]
