"""Playlists are served to a live, entitled session, with every segment signed.

The object store is a local S3-compatible server (moto).
"""

# ruff: noqa: E501
# covers: streaming-service | GET /api/v1/playback/{session_id}/{expires}/{signature}/{name} | authn,authz,contract,fuzz,ratelimit

import base64
import fnmatch
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import boto3
import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from httpx import ASGITransport, AsyncClient
from moto.server import ThreadedMotoServer

from app import delivery, signing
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


@pytest.fixture
def cloudfront(monkeypatch):
    """Deliver through CloudFront with a key made here; counts the signatures made."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signed: list[bytes] = []

    class Counting:
        def sign(self, message, *args):
            signed.append(message)
            return key.sign(message, *args)

    monkeypatch.setattr(signing, "_private_key", lambda _pem: Counting())
    monkeypatch.setattr(settings, "MEDIA_URL_SIGNER", "cloudfront")
    monkeypatch.setattr(settings, "CLOUDFRONT_MEDIA_DOMAIN", "media.example.net")
    monkeypatch.setattr(settings, "CLOUDFRONT_KEY_PAIR_ID", "K1")
    monkeypatch.setattr(settings, "CLOUDFRONT_PRIVATE_KEY", "a key")
    return key, signed


def _decode(value: str) -> bytes:
    return base64.b64decode(value.translate(str.maketrans("-_~", "+=/")))


async def test_a_playlist_takes_one_signature_however_long_it_is(cloudfront):
    key, signed = cloudfront
    playlist = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n' + "".join(
        f"#EXTINF:6.0,\nseg_{i:04}.ts\n" for i in range(1100)
    )
    lines = delivery._rewrite(
        playlist, "media/j/hls", 2_000_000_000, signing.configured_signer(delivery._now)
    ).splitlines()
    urls = [line for line in lines if not line.startswith("#")]
    urls.append(lines[1].split('"')[1])
    assert len(urls) == 1101 and len(signed) == 1
    assert len({urlparse(url).query for url in urls}) == 1
    assert urls[0].startswith("https://media.example.net/media/j/hls/seg_0000.ts?")

    # The signature verifies with SHA-256 over the policy, as CloudFront will check it.
    query = parse_qs(urlparse(urls[0]).query)
    assert query["Key-Pair-Id"] == ["K1"] and query["Hash-Algorithm"] == ["SHA256"]
    policy = _decode(query["Policy"][0])
    key.public_key().verify(
        _decode(query["Signature"][0]), policy, padding.PKCS1v15(), hashes.SHA256()
    )
    statement = json.loads(policy)["Statement"][0]
    assert statement["Condition"] == {"DateLessThan": {"AWS:EpochTime": 2000000000}}

    # It opens this job's pieces and nothing else.
    resource = statement["Resource"]
    assert resource == "https://media.example.net/media/j/hls/*"
    assert all(fnmatch.fnmatchcase(url.split("?")[0], resource) for url in urls)
    for other in ("media/k/hls/seg_0000.ts", "media/j2/hls/seg_0000.ts", "media/j/seg_0000.ts"):
        assert not fnmatch.fnmatchcase(f"https://media.example.net/{other}", resource)


async def test_a_playlist_of_playlists_needs_no_signature(cloudfront):
    _, signed = cloudfront
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nindex_0.m3u8\n"
    assert (
        delivery._rewrite(
            master, "media/j/hls", 2_000_000_000, signing.configured_signer(delivery._now)
        )
        == master
    )
    assert signed == []


async def test_a_playlist_is_compressed_for_a_player_that_can_read_it(viewer):
    http, started, _ = viewer
    url = started["playback_url"].replace("master.m3u8", "index_0.m3u8")
    packed = await http.get(url, headers={"Accept-Encoding": "gzip, br"})
    assert packed.headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in packed.headers["vary"] and "seg_0_000.ts" in packed.text
    plain = await http.get(url, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and "seg_0_000.ts" in plain.text


@pytest.mark.parametrize("name", ["index_0.m3u8", "master.m3u8"])
@pytest.mark.parametrize(
    "missing",
    [
        "MEDIA_URL_SIGNER",
        "CLOUDFRONT_MEDIA_DOMAIN",
        "CLOUDFRONT_KEY_PAIR_ID",
        "CLOUDFRONT_PRIVATE_KEY",
    ],
)
async def test_without_a_configured_signer_no_playlist_is_served(
    viewer, cloudfront, monkeypatch, missing, name
):
    http, started, _ = viewer
    monkeypatch.setattr(settings, missing, "")
    response = await http.get(started["playback_url"].replace("master.m3u8", name))
    assert response.status_code == 503 and "seg_0" not in response.text


async def test_the_local_store_signer_is_for_development_only(media, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(signing.DeliveryNotConfigured):
        signing.configured_signer(delivery._now)


async def test_a_key_that_cannot_be_read_signs_nothing(viewer, cloudfront, monkeypatch):
    http, started, _ = viewer
    monkeypatch.setattr(signing, "_private_key", signing.load_private_key)
    monkeypatch.setattr(settings, "CLOUDFRONT_PRIVATE_KEY", "not a key")
    response = await http.get(started["playback_url"].replace("master.m3u8", "index_0.m3u8"))
    assert response.status_code == 503 and "seg_0" not in response.text
