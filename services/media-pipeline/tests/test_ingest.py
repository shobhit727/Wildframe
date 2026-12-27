"""An uploaded file becomes a playable, registered title.

The object store here is a local S3-compatible server (moto) and ffmpeg is the
real binary; the other services are stood in for by ``FakeCatalog``.
"""

import shutil
import subprocess
from uuid import uuid4

import boto3
import httpx
import pytest
import pytest_asyncio
from moto.server import ThreadedMotoServer
from sqlalchemy.ext.asyncio import async_sessionmaker
from wildframe_events import DomainEvent, Topic
from wildframe_events.subscriber import PermanentFailure

from app.consumer import handle_content_uploaded
from app.core import stages
from app.core.catalog import Catalog, CatalogUnavailable, HttpCatalog, UploadTargetRefused
from app.core.metrics import PIPELINE_FAILURES
from app.core.settings import settings
from app.models import PipelineJobStatus
from app.repositories import PipelineJobRepository, PipelineStageLogRepository
from app.services import MediaPipelineService
from app.worker import run_next_job

pytestmark = pytest.mark.asyncio

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


class FakeCatalog(Catalog):
    def __init__(self, refuse=False, unavailable=False):
        self.refuse, self.unavailable = refuse, unavailable
        self.registered = []

    async def check_target(self, content_id, episode_id, creator_id):
        if self.unavailable:
            raise CatalogUnavailable("content-service is down")
        if self.refuse:
            raise UploadTargetRefused("Title belongs to another creator")

    async def register(self, **asset):
        self.registered.append(asset)


@pytest.fixture(scope="module")
def s3_url():
    server = ThreadedMotoServer(port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://127.0.0.1:{port}"
    server.stop()


@pytest.fixture
def s3(s3_url, monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "local-test")
    client = boto3.client("s3", endpoint_url=s3_url, region_name="us-east-1")
    for bucket in ("uploads", "media"):
        client.create_bucket(Bucket=bucket)
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "s3")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", s3_url)
    monkeypatch.setattr(settings, "MEDIA_SOURCE_BUCKET", "uploads")
    monkeypatch.setattr(settings, "MEDIA_BUCKET", "media")
    return client


@pytest_asyncio.fixture
async def sessions(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setattr(settings, "PIPELINE_QUARANTINE_ROOT", str(tmp_path / "quarantine"))
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


def _uploaded(session_id=None, **payload):
    session_id = session_id or uuid4()
    body = {
        "session_id": str(session_id),
        "creator_id": str(uuid4()),
        "content_id": str(uuid4()),
        "episode_id": None,
        "storage_key": f"uploads/{session_id}/final",
        **payload,
    }
    return DomainEvent(topic=Topic.CONTENT_UPLOADED, key=str(session_id), payload=body)


async def _job(sessions, upload_session_id):
    async with sessions() as session:
        return await PipelineJobRepository(session).get_by_upload_session(upload_session_id)


async def test_an_upload_event_queues_one_job_however_often_it_arrives(sessions):
    session_id = uuid4()
    event = _uploaded(session_id)
    await handle_content_uploaded(event, sessions)
    first = await _job(sessions, session_id)
    await handle_content_uploaded(event, sessions)
    assert first.status == PipelineJobStatus.PENDING
    assert (await _job(sessions, session_id)).id == first.id


async def test_an_upload_with_no_title_is_not_processed(sessions):
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id, content_id=None), sessions)
    assert await _job(sessions, session_id) is None


@pytest.mark.parametrize("change", [{"storage_key": "elsewhere/x"}, {"creator_id": "nobody"}])
async def test_a_malformed_upload_event_is_quarantined(sessions, change):
    with pytest.raises(PermanentFailure):
        await handle_content_uploaded(_uploaded(**change), sessions)


@needs_ffmpeg
async def test_an_uploaded_video_is_stored_and_registered(sessions, s3, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_PIPELINE_ADAPTERS", "ffmpeg")
    monkeypatch.setattr(stages, "ClamavScanner", lambda *_: stages.StubVirusScanner())
    source = tmp_path / "source.mp4"
    subprocess.run(  # noqa: ASYNC221 - test fixture, nothing else is waiting
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
         "-t", "2", "-pix_fmt", "yuv420p", str(source)],
        check=True,
    )  # fmt: skip
    session_id = uuid4()
    s3.upload_file(str(source), "uploads", f"uploads/{session_id}/final")
    event = _uploaded(session_id)
    catalog = FakeCatalog()
    await handle_content_uploaded(event, sessions)

    assert await run_next_job(sessions, catalog) is True

    job = await _job(sessions, session_id)
    assert job.status == PipelineJobStatus.COMPLETED, job.error
    (asset,) = catalog.registered
    assert asset["hls_master_key"] == f"media/{job.id}/hls/master.m3u8"
    assert asset["upload_id"] == str(session_id) and len(asset["sha256"]) == 64
    assert asset["uploaded_at"] == event.occurred_at
    keys = {o["Key"] for o in s3.list_objects_v2(Bucket="media")["Contents"]}
    master = s3.get_object(Bucket="media", Key=asset["hls_master_key"])["Body"].read().decode()
    for variant in [line for line in master.splitlines() if line.endswith(".m3u8")]:
        key = f"media/{job.id}/hls/{variant}"
        playlist = s3.get_object(Bucket="media", Key=key)["Body"].read().decode()
        segments = [line for line in playlist.splitlines() if line.endswith(".ts")]
        assert segments and {f"media/{job.id}/hls/{s}" for s in segments} <= keys


async def test_an_upload_for_someone_elses_title_fails_visibly(sessions):
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    catalog = FakeCatalog(refuse=True)
    before = PIPELINE_FAILURES.labels(stage="upload_target")._value.get()

    await run_next_job(sessions, catalog)

    job = await _job(sessions, session_id)
    assert job.status == PipelineJobStatus.FAILED and "another creator" in job.error
    assert job.stage_versions == {} and catalog.registered == []
    assert PIPELINE_FAILURES.labels(stage="upload_target")._value.get() == before + 1


async def test_a_catalog_outage_leaves_the_job_queued(sessions):
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)

    await run_next_job(sessions, FakeCatalog(unavailable=True))

    assert (await _job(sessions, session_id)).status == PipelineJobStatus.PENDING


async def test_a_failed_job_can_be_retried(sessions):
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    await run_next_job(sessions, FakeCatalog(refuse=True))
    failed = await _job(sessions, session_id)
    async with sessions() as session:
        service = MediaPipelineService(
            PipelineJobRepository(session), PipelineStageLogRepository(session)
        )
        job = await service.retry_job(failed.id)
    assert job.status == PipelineJobStatus.PENDING and job.error is None


async def test_the_catalog_sends_each_service_its_own_token():
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers["x-internal-token"], request.method))
        return httpx.Response(200, json={})

    catalog = HttpCatalog(
        content_url="http://content",
        content_token="c-token",
        streaming_url="http://streaming",
        streaming_token="s-token",
        transport=httpx.MockTransport(handler),
    )
    await catalog.register(
        content_id=str(uuid4()),
        episode_id=None,
        creator_id=str(uuid4()),
        job_id=str(uuid4()),
        hls_master_key="media/j/hls/master.m3u8",
        upload_id=str(uuid4()),
        sha256="a" * 64,
        uploaded_at="2026-01-01T00:00:00+00:00",
    )
    # Streaming first: a title must never be ready before it can be played.
    assert seen == [("streaming", "s-token", "PUT"), ("content", "c-token", "PUT")]


@pytest.mark.parametrize("status,error", [(409, UploadTargetRefused), (500, CatalogUnavailable)])
async def test_the_catalog_tells_refusal_from_outage(status, error):
    catalog = HttpCatalog(
        content_url="http://content",
        content_token="c",
        streaming_url="http://streaming",
        streaming_token="s",
        transport=httpx.MockTransport(lambda r: httpx.Response(status, json={"detail": "no"})),
    )
    with pytest.raises(error):
        await catalog.check_target(str(uuid4()), None, str(uuid4()))


async def test_dash_namespaces_are_not_origin_urls(tmp_path):
    from app.core.security import UnsafeInput, validate_manifest_no_origin_urls

    manifest = tmp_path / "manifest.mpd"
    manifest.write_text(
        '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" xmlns:xsi="http://www.w3.org/2001/XMLSchema-'
        'instance" xsi:schemaLocation="urn:mpeg:DASH http://standards.iso.org/x.xsd"></MPD>'
    )
    validate_manifest_no_origin_urls(str(manifest))
    manifest.write_text("<MPD><BaseURL>https://origin.example/</BaseURL></MPD>")
    with pytest.raises(UnsafeInput):
        validate_manifest_no_origin_urls(str(manifest))
