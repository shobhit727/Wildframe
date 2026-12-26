"""Playlists are served to a live, entitled session, with every segment signed.

The object store is a local S3-compatible server (moto).
"""

# ruff: noqa: E501
# covers: streaming-service | GET /api/v1/playback/{session_id}/{expires}/{signature}/{name} | authn,authz,contract,fuzz,ratelimit

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import boto3
import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from httpx import ASGITransport, AsyncClient
from moto.server import ThreadedMotoServer

from app import delivery
from app.api.routes import get_current_user_id
from app.core.settings import settings
from app.entitlement import Decision
from app.main import app
from app.repositories import MediaAssetRepository
from test_media_assets import postgres_url, session  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module")
def s3_url():
    server = ThreadedMotoServer(port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://127.0.0.1:{port}"
    server.stop()


@pytest.fixture
def media(s3_url, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "local-test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "local-test")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", s3_url)
    monkeypatch.setattr(settings, "MEDIA_BUCKET", "media")
    monkeypatch.setattr(settings, "MEDIA_URL_SIGNER", "s3")
    client = boto3.client("s3", endpoint_url=s3_url, region_name="us-east-1")
    client.create_bucket(Bucket="media")
    return client


@pytest_asyncio.fixture
async def viewer(session, media, viewer_entitled):  # noqa: F811
    from app.core.database import db_manager

    user_id, content_id, job_id = uuid4(), uuid4(), uuid4()
    prefix = f"media/{job_id}/hls"
    for name, body in {
        "master.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nindex_0.m3u8\n",
        "index_0.m3u8": "#EXTM3U\n#EXTINF:2.0,\nseg_0_000.ts\n#EXT-X-ENDLIST\n",
        "seg_0_000.ts": "video-bytes",
    }.items():
        media.put_object(Bucket="media", Key=f"{prefix}/{name}", Body=body.encode())
    viewer_entitled.return_value = Decision(True, "ok", job_id=job_id)
    assert await MediaAssetRepository(session).add(
        content_id=content_id,
        episode_id=None,
        job_id=job_id,
        hls_master_key=f"{prefix}/master.m3u8",
    )

    async def current():
        yield session

    app.dependency_overrides[db_manager.get_session] = current
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        response = await http.post(
            "/api/v1/playback-sessions",
            json={"user_id": str(user_id), "content_id": str(content_id), "device_id": "d"},
        )
        assert response.status_code == 201, response.text
        app.dependency_overrides.pop(get_current_user_id)
        yield http, response.json(), prefix
    app.dependency_overrides.clear()


async def test_every_segment_of_a_playlist_is_signed(viewer):
    http, started, prefix = viewer
    master = await http.get(started["playback_url"])
    assert master.status_code == 200 and "index_0.m3u8" in master.text
    assert master.headers["cache-control"] == "private, no-store"
    variant = await http.get(started["playback_url"].replace("master.m3u8", "index_0.m3u8"))
    (segment,) = [line for line in variant.text.splitlines() if not line.startswith("#")]
    parsed = urlparse(segment)
    assert parsed.path == f"/media/{prefix}/seg_0_000.ts" and "Signature" in parsed.query
    async with httpx.AsyncClient() as storage:
        assert (await storage.get(segment)).content == b"video-bytes"


@pytest.mark.parametrize("change", ["signature", "expires", "session", "name", "junk"])
async def test_an_altered_playlist_url_is_refused(viewer, change):
    http, started, _ = viewer
    parts = started["playback_url"].split("/")
    index = {"session": -4, "expires": -3, "signature": -2, "name": -1, "junk": -3}[change]
    parts[index] = {
        "signature": "0" * 64,
        "expires": str(int(parts[-3]) + 1),
        "session": str(uuid4()),
        "name": "..%2Fsecret.m3u8",
        "junk": "soon",
    }[change]
    response = await http.get("/".join(parts))
    assert response.status_code in (403, 404, 422) and "#EXTM3U" not in response.text


async def test_an_expired_grant_is_refused(viewer, monkeypatch):
    http, started, _ = viewer
    monkeypatch.setattr(delivery, "_now", lambda: 10**11)
    assert (await http.get(started["playback_url"])).status_code == 403


async def test_access_lost_after_the_start_stops_the_playlist(viewer, viewer_entitled):
    http, started, _ = viewer
    viewer_entitled.return_value = Decision(False, "payment_required")
    assert (await http.get(started["playback_url"])).status_code == 402


async def test_licensed_elsewhere_is_refused_here(viewer, viewer_entitled):
    http, started, _ = viewer
    viewer_entitled.return_value = Decision(False, "not_licensed_here")
    response = await http.get(started["playback_url"], headers={"X-Viewer-Country": "FR"})
    assert response.status_code == 451 and "#EXTM3U" not in response.text
    assert viewer_entitled.call_args.args[3] == "FR"


async def test_segment_urls_never_outlive_the_licence(viewer, viewer_entitled):
    http, started, _ = viewer
    viewer_entitled.return_value = Decision(
        True, "ok", datetime.now(UTC) + timedelta(seconds=90), viewer_entitled.return_value.job_id
    )
    variant = await http.get(started["playback_url"].replace("master.m3u8", "index_0.m3u8"))
    (segment,) = [line for line in variant.text.splitlines() if not line.startswith("#")]
    assert int(parse_qs(urlparse(segment).query)["X-Amz-Expires"][0]) <= 90


async def test_media_that_cannot_be_read_is_a_502(viewer, media):
    http, started, prefix = viewer
    media.delete_object(Bucket="media", Key=f"{prefix}/master.m3u8")
    assert (await http.get(started["playback_url"])).status_code == 502


async def test_a_title_with_no_media_of_its_own_still_starts(viewer, viewer_entitled):
    """A series page opens a session before an episode is chosen."""
    _, started, _ = viewer
    viewer_entitled.return_value = Decision(True, "ok")
    user_id = started["user_id"]
    app.dependency_overrides[get_current_user_id] = lambda: UUID(user_id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        response = await http.post(
            "/api/v1/playback-sessions",
            json={"user_id": user_id, "content_id": str(uuid4()), "device_id": "d"},
        )
    assert response.status_code == 201 and response.json()["playback_url"] is None


async def test_an_ended_session_gets_no_playlist(viewer, session):  # noqa: F811
    from app.repositories import PlaybackSessionRepository

    http, started, _ = viewer
    await PlaybackSessionRepository(session).mark_completed(started["id"])
    await session.commit()
    assert (await http.get(started["playback_url"])).status_code == 403


async def test_a_viewer_without_access_cannot_start(viewer, viewer_entitled):
    http, started, _ = viewer
    viewer_entitled.return_value = Decision(False, "payment_required")
    user_id = started["user_id"]
    app.dependency_overrides[get_current_user_id] = lambda: UUID(user_id)
    response = await http.post(
        "/api/v1/playback-sessions",
        json={"user_id": user_id, "content_id": started["content_id"], "device_id": "d"},
    )
    assert response.status_code == 402


async def test_cloudfront_urls_are_signed_with_the_configured_key(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    monkeypatch.setattr(settings, "MEDIA_URL_SIGNER", "cloudfront")
    monkeypatch.setattr(settings, "CLOUDFRONT_MEDIA_DOMAIN", "media.example.net")
    monkeypatch.setattr(settings, "CLOUDFRONT_KEY_PAIR_ID", "K1")
    monkeypatch.setattr(settings, "CLOUDFRONT_PRIVATE_KEY", pem)
    url = delivery.sign_media_url("media/j/hls/seg_0_000.ts", 2_000_000_000)
    assert url.startswith("https://media.example.net/media/j/hls/seg_0_000.ts?")
    assert "Expires=2000000000" in url and "Key-Pair-Id=K1" in url
    # The signature verifies with SHA-256 over the canned policy, as CloudFront will check it.
    query = parse_qs(urlparse(url).query)
    assert query["Hash-Algorithm"] == ["SHA256"]
    policy = (
        '{"Statement":[{"Resource":"https://media.example.net/media/j/hls/seg_0_000.ts",'
        '"Condition":{"DateLessThan":{"AWS:EpochTime":2000000000}}}]}'
    )
    signature = query["Signature"][0].translate(str.maketrans("-_~", "+=/"))
    key.public_key().verify(
        base64.b64decode(signature), policy.encode(), padding.PKCS1v15(), hashes.SHA256()
    )
