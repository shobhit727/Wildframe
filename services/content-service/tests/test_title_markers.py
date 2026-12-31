"""Skip markers: per uploaded version, checked in the schema and in the database."""

# covers: content-service | GET /api/v1/title-versions/{upload_id}/markers | authn,authz,contract,fuzz,ratelimit
# covers: content-service | PUT /api/v1/title-versions/{upload_id}/markers | authn,authz,contract,fuzz,ratelimit

import json
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.api.routes import get_admin_identity
from app.core.database import db_manager
from app.main import app
from app.models import Content, ContentType, TitleMarker, TitleVersion
from app.models.audit import Base as AuditBase
from app.models.audit import ContentAudit

ADMIN = uuid4()


@pytest_asyncio.fixture
async def client(db_session):
    async def session():
        yield db_session

    # The audit table is on its own Base, which db_session does not create.
    async with db_session.bind.begin() as conn:
        await conn.run_sync(AuditBase.metadata.drop_all)
        await conn.run_sync(AuditBase.metadata.create_all)
    app.dependency_overrides[db_manager.get_session] = session
    app.dependency_overrides[get_admin_identity] = lambda: str(ADMIN)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http
    app.dependency_overrides.pop(db_manager.get_session, None)
    app.dependency_overrides.pop(get_admin_identity, None)


async def _version(db, minutes: int | None = 45, status: str = "approved") -> TitleVersion:
    title = Content(
        title="Film",
        slug=f"film-{uuid4().hex[:8]}",
        description="d",
        content_type=ContentType.MOVIE,
        creator_id=uuid4(),
        duration_minutes=minutes,
    )
    db.add(title)
    await db.flush()
    version = TitleVersion(
        upload_id=uuid4(),
        content_id=title.id,
        job_id=uuid4(),
        sha256="a" * 64,
        status=status,
        uploaded_at=datetime(2026, 1, 1),
    )
    db.add(version)
    await db.commit()
    return version


def _url(version) -> str:
    return f"/api/v1/title-versions/{version.upload_id}/markers"


def _mark(kind, start, end=None) -> dict:
    return {"kind": kind, "start_ms": start, "end_ms": end}


GOOD = [
    _mark("recap", 0, 30_000),
    _mark("intro", 30_000, 90_000),  # starts where the recap ends
    _mark("credits", 2_600_000),
]


async def _put(client, version, markers):
    return await client.put(_url(version), json={"markers": markers})


async def test_set_read_correct_and_clear(client, db_session):
    version = await _version(db_session)
    assert (await client.get(_url(version))).json()["markers"] == []

    assert (await _put(client, version, GOOD)).status_code == 200
    answer = (await client.get(_url(version))).json()
    assert answer["markers"] == GOOD
    assert answer["updated_by"] == str(ADMIN) and answer["updated_at"]

    # A published version may be corrected; one request is the whole set.
    fixed = [_mark("intro", 1000, 2000)]
    assert (await _put(client, version, fixed)).json()["markers"] == fixed
    assert (await _put(client, version, [])).json()["markers"] == []

    log = (await db_session.scalars(select(ContentAudit))).all()
    assert [row.event_type for row in log] == ["title_markers_set"] * 3
    first = json.loads(log[0].details)
    assert first["actor"] == str(ADMIN) and first["upload_id"] == str(version.upload_id)
    assert log[0].content_id == version.content_id


async def test_a_new_version_starts_without_times(client, db_session):
    old = await _version(db_session)
    await _put(client, old, GOOD)
    new = TitleVersion(
        upload_id=uuid4(),
        content_id=old.content_id,
        job_id=uuid4(),
        sha256="b" * 64,
        status="pending",
        uploaded_at=datetime(2026, 2, 1),
    )
    db_session.add(new)
    await db_session.commit()
    assert (await client.get(_url(new))).json()["markers"] == []


@pytest.mark.parametrize(
    "markers",
    [
        [_mark("recap", 0, 30_000), _mark("intro", 29_999, 90_000)],
        [_mark("intro", 10_000, 90_000), _mark("recap", 20_000, 30_000)],
        [_mark("credits", 60_000), _mark("intro", 70_000, 80_000)],
    ],
    ids=["partly", "inside", "after-open-credits"],
)
async def test_overlapping_ranges_are_refused(client, db_session, markers):
    version = await _version(db_session)
    answer = await _put(client, version, markers)
    assert answer.status_code == 422 and "overlap" in answer.text


@pytest.mark.parametrize(
    "markers",
    [
        [_mark("intro", -1, 5000)],
        [_mark("intro", 5000, 5000)],
        [_mark("intro", 5000, 4000)],
        [_mark("intro", 5000)],
        [_mark("recap", 0)],
        [_mark("intro", 0, 1000), _mark("intro", 2000, 3000)],
        [_mark("outro", 0, 1000)],
        [_mark("credits", 2**31)],
    ],
    ids=["negative", "empty", "backwards", "intro-open", "recap-open", "twice", "kind", "huge"],
)
async def test_broken_requests_are_refused(client, db_session, markers):
    version = await _version(db_session)
    assert (await _put(client, version, markers)).status_code == 422
    assert await db_session.scalar(select(func.count()).select_from(TitleMarker)) == 0


async def test_times_past_the_running_time_are_refused(client, db_session):
    version = await _version(db_session, minutes=10)  # limit: 11 minutes
    for marker in (_mark("credits", 660_000), _mark("intro", 0, 660_001)):
        answer = await _put(client, version, [marker])
        assert answer.status_code == 422 and "running time" in answer.text
    assert (await _put(client, version, [_mark("intro", 0, 660_000)])).status_code == 200


async def test_unknown_running_time_is_not_checked(client, db_session):
    version = await _version(db_session, minutes=None)
    assert (await _put(client, version, [_mark("credits", 90_000_000)])).status_code == 200


async def test_unknown_version(client):
    url = f"/api/v1/title-versions/{uuid4()}/markers"
    assert (await client.get(url)).status_code == 404
    assert (await client.put(url, json={"markers": []})).status_code == 404


@pytest.mark.parametrize("method", ["get", "put"])
async def test_only_who_may_approve_a_version_may_see_or_set_them(client, db_session, method):
    version = await _version(db_session)
    app.dependency_overrides.pop(get_admin_identity)
    kwargs = {"json": {"markers": GOOD}} if method == "put" else {}
    anonymous = await client.request(method, _url(version), **kwargs)
    assert anonymous.status_code == 401
    assert await db_session.scalar(select(func.count()).select_from(TitleMarker)) == 0


async def test_a_signed_in_non_admin_is_refused(client, db_session, monkeypatch):
    version = await _version(db_session)
    app.dependency_overrides.pop(get_admin_identity)

    async def identity(authorization, *, with_role=False):
        return version.upload_id, "user", 0

    monkeypatch.setattr("app.api.routes._require_identity", identity)
    headers = {"Authorization": "Bearer viewer"}
    assert (await client.get(_url(version), headers=headers)).status_code == 403
    answer = await client.put(_url(version), json={"markers": GOOD}, headers=headers)
    assert answer.status_code == 403


def _row(version, kind, start, end) -> TitleMarker:
    return TitleMarker(
        upload_id=version.upload_id,
        kind=kind,
        start_ms=start,
        end_ms=end,
        updated_by=ADMIN,
        updated_at=datetime(2026, 1, 1),
    )


@pytest.mark.parametrize(
    "rows, constraint",
    [
        ([("recap", 0, 100), ("intro", 99, 200)], "ex_title_markers_no_overlap"),
        ([("credits", 50, None), ("intro", 60, 70)], "ex_title_markers_no_overlap"),
        ([("intro", -1, 5)], "ck_title_markers_start"),
        ([("intro", 5, 5)], "ck_title_markers_end"),
        ([("intro", 5, None)], "ck_title_markers_open_end"),
        ([("outro", 0, 5)], "ck_title_markers_kind"),
    ],
)
async def test_the_database_refuses_broken_rows_on_its_own(db_session, rows, constraint):
    version = await _version(db_session)
    db_session.add_all([_row(version, *row) for row in rows])
    with pytest.raises(IntegrityError, match=constraint):
        await db_session.commit()
    await db_session.rollback()


async def test_deleted_with_the_version(db_session):
    version = await _version(db_session)
    db_session.add(_row(version, "intro", 0, 5))
    await db_session.commit()
    await db_session.execute(
        delete(TitleVersion).where(TitleVersion.upload_id == version.upload_id)
    )
    await db_session.commit()
    assert await db_session.scalar(select(func.count()).select_from(TitleMarker)) == 0
