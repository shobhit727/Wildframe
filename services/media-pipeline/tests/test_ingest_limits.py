"""What processing accepts, how long it may take, and how a job that cannot finish ends."""

import asyncio
import os
import subprocess
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api import media_pipeline_routes as routes
from app.consumer import handle_content_uploaded
from app.core import ffmpeg, stages
from app.core.catalog import CatalogMisconfigured, HttpCatalog
from app.core.metrics import INTERNAL_AUTH_FAILURES
from app.core.settings import settings
from app.models import PipelineJobStatus
from app.repositories import PipelineJobRepository, PipelineStageLogRepository
from app.services import MediaPipelineService
from app.worker import run_next_job, sweep_orphans, worker_count

from tests import test_ingest

# The fixtures of the end-to-end tests.
FakeCatalog, needs_ffmpeg = test_ingest.FakeCatalog, test_ingest.needs_ffmpeg
s3, s3_url, sessions = test_ingest.s3, test_ingest.s3_url, test_ingest.sessions
_job, _uploaded = test_ingest._job, test_ingest._uploaded

pytestmark = pytest.mark.asyncio

DASH = (
    b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period><AdaptationSet>'
    b"<Representation><BaseURL>/etc/hostname</BaseURL></Representation></AdaptationSet></Period></MPD>"
)


@pytest.fixture(autouse=True)
def fresh_counters():
    MediaPipelineService._circuit_breaker.clear()
    MediaPipelineService._breaker_opened.clear()
    MediaPipelineService._content_concurrency.clear()
    MediaPipelineService._creator_concurrency.clear()
    MediaPipelineService._global_active_jobs = 0


@pytest.fixture
def real_media(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_PIPELINE_ADAPTERS", "ffmpeg")
    monkeypatch.setattr(stages, "ClamavScanner", lambda *a: stages.StubVirusScanner())


def _video(path, seconds, *extra):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
         "-t", str(seconds), "-pix_fmt", "yuv420p", *extra, str(path)],
        check=True,
    )  # fmt: skip
    return path.read_bytes()


async def _upload_and_run(sessions, s3, body, catalog=None):
    session_id = uuid4()
    s3.put_object(Bucket="uploads", Key=f"uploads/{session_id}/final", Body=body)
    catalog = catalog or FakeCatalog()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    await run_next_job(sessions, catalog)
    return await _job(sessions, session_id), catalog


async def _logs(sessions, job, stage):
    async with sessions() as session:
        logs = await PipelineStageLogRepository(session).list_for_job(job.id)
    return [log for log in logs if log.stage == stage]


@needs_ffmpeg
@pytest.mark.parametrize("body", [DASH, b"#EXTM3U\n/etc/hostname\n", b"not a video" * 100])
async def test_only_media_containers_are_accepted(sessions, s3, real_media, body):
    job, catalog = await _upload_and_run(sessions, s3, body)
    assert job.status == PipelineJobStatus.FAILED and "MP4" in job.error
    assert catalog.registered == []
    assert len(await _logs(sessions, job, "metadata_extract")) == 1


@needs_ffmpeg
async def test_every_input_is_opened_as_a_named_container_from_local_files(
    sessions, s3, real_media, tmp_path, monkeypatch
):
    seen, real = [], ffmpeg.run_process

    async def record(argv, **kwargs):
        seen.append((argv, kwargs.get("cwd")))
        return await real(argv, **kwargs)

    monkeypatch.setattr(ffmpeg, "run_process", record)
    job, _ = await _upload_and_run(sessions, s3, _video(tmp_path / "s.mp4", 2))
    assert job.status == PipelineJobStatus.COMPLETED, job.error
    for argv, cwd in seen:
        assert cwd and str(job.id) in cwd
        inputs = [i for i, arg in enumerate(argv) if arg == "-i"] or [len(argv) - 1]
        start = 0
        for index in inputs:
            options = argv[start:index]
            assert options[options.index("-protocol_whitelist") + 1] == "file", argv
            assert "-f" in options, argv
            start = index + 2


async def test_media_tools_get_none_of_the_services_environment(monkeypatch):
    monkeypatch.setenv("CONTENT_INTERNAL_TOKEN", "should-not-be-inherited")
    _, out, _, _, _ = await ffmpeg.run_process(["/usr/bin/env"], timeout=5)
    assert b"should-not-be-inherited" not in out and b"PATH=" in out


@needs_ffmpeg
async def test_a_truncated_file_fails(sessions, s3, real_media, tmp_path):
    data = _video(tmp_path / "s.mp4", 60, "-movflags", "+faststart")
    job, catalog = await _upload_and_run(sessions, s3, data[: len(data) // 2])
    assert job.status == PipelineJobStatus.FAILED and "incomplete" in job.error
    assert catalog.registered == []


async def test_a_two_hour_1080p_film_fits_its_time_limit():
    film = {"duration_seconds": 7200.0, "width": 1920, "height": 1080}
    # 4.3 CPU-seconds per second of 1080p for all renditions, measured.
    assert stages.processing_budget(film, threads=2) > 4.3 * 7200 / 2 * 1.5
    assert stages.processing_budget({"duration_seconds": 2}, threads=2) == (
        settings.PIPELINE_STAGE_TIMEOUT_SECONDS
    )


@pytest.mark.parametrize("setting,cpus,expected", [(1, 8, 1), (4, 8, 4), (4, 2, 1), (8, 1, 1)])
async def test_encodes_per_pod_follow_the_setting_and_the_cpu(monkeypatch, setting, cpus, expected):
    monkeypatch.setattr(settings, "PIPELINE_ENCODES_PER_POD", setting)
    monkeypatch.setattr(settings, "PIPELINE_MAX_CPU_THREADS", 2)
    monkeypatch.setattr("app.worker.pod_cpus", lambda: cpus)
    assert worker_count() == expected


async def test_rejected_files_never_stop_the_next_one(sessions, monkeypatch):
    scans = []

    async def infected(self, path):
        scans.append(path)
        return False

    with monkeypatch.context() as patch:
        patch.setattr(stages.StubVirusScanner, "scan", infected)
        for _ in range(settings.PIPELINE_CIRCUIT_BREAKER_THRESHOLD + 1):
            await handle_content_uploaded(_uploaded(), sessions)
            assert await run_next_job(sessions, FakeCatalog())
    assert len(scans) == settings.PIPELINE_CIRCUIT_BREAKER_THRESHOLD + 1  # once each

    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    await run_next_job(sessions, FakeCatalog())
    job = await _job(sessions, session_id)
    assert job.current_stage != "virus_scan" and "circuit" not in (job.error or "")


async def test_an_open_circuit_closes_again(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_CIRCUIT_BREAKER_COOLDOWN_SECONDS", 0.0)
    service = MediaPipelineService.__new__(MediaPipelineService)
    for _ in range(settings.PIPELINE_CIRCUIT_BREAKER_THRESHOLD):
        service._record_stage_failure("s3_upload")
    service._check_circuit_breaker("s3_upload")


async def test_a_refused_internal_key_is_counted_at_once():
    catalog = HttpCatalog(
        content_url="http://c",
        content_token="x",
        streaming_url="http://s",
        streaming_token="y",
        transport=httpx.MockTransport(lambda r: httpx.Response(401, json={})),
    )
    before = INTERNAL_AUTH_FAILURES._value.get()
    with pytest.raises(CatalogMisconfigured):
        await catalog.check_target(str(uuid4()), None, str(uuid4()))
    assert INTERNAL_AUTH_FAILURES._value.get() == before + 1


async def test_a_job_that_keeps_losing_its_worker_ends_as_failed(sessions, monkeypatch):
    class Killed(BaseException):
        pass

    async def die(self, *args, **kwargs):
        raise Killed()

    monkeypatch.setattr(stages.StubMultiBitrateEncoder, "encode", die)
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    for _ in range(settings.PIPELINE_MAX_JOB_RESTARTS + 2):
        try:
            await run_next_job(sessions, FakeCatalog())
        except Killed:
            pass
        async with sessions() as session:
            await session.execute(
                text("update pipeline_jobs set leased_by='gone', leased_at=now()-interval '1 day'")
            )
            await session.commit()
    job = await _job(sessions, session_id)
    assert job.status == PipelineJobStatus.FAILED and "stopped" in job.error


async def test_a_busy_creator_still_gets_a_job_row(sessions):
    creator, session_id = uuid4(), uuid4()
    MediaPipelineService._creator_concurrency[creator] = settings.PIPELINE_MAX_JOBS_PER_CREATOR
    await handle_content_uploaded(_uploaded(session_id, creator_id=str(creator)), sessions)
    assert (await _job(sessions, session_id)).status == PipelineJobStatus.PENDING
    assert await run_next_job(sessions, FakeCatalog()) is False
    assert (await _job(sessions, session_id)).status == PipelineJobStatus.PENDING


async def test_a_database_error_while_renewing_releases_the_job(sessions, monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_JOB_LEASE_SECONDS", 1.5)
    real, hit = PipelineJobRepository.renew_lease, []

    async def drop_connection(self, *args):
        if not hit:
            hit.append(1)
            pid = (await self.session.execute(text("select pg_backend_pid()"))).scalar()
            async with sessions() as other:
                await other.execute(text(f"select pg_terminate_backend({int(pid)})"))
                await other.commit()
        return await real(self, *args)

    async def slow(self, path, out_dir, bitrates, **kwargs):
        await asyncio.sleep(1.3)
        return dict.fromkeys(bitrates, "x")

    monkeypatch.setattr(PipelineJobRepository, "renew_lease", drop_connection)
    monkeypatch.setattr(stages.StubMultiBitrateEncoder, "encode", slow)
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    await run_next_job(sessions, FakeCatalog())
    job = await _job(sessions, session_id)
    assert hit and job.leased_by is None and MediaPipelineService._global_active_jobs == 0


async def test_staff_can_read_a_job_and_strangers_cannot(sessions):
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    job = await _job(sessions, session_id)
    async with sessions() as session:
        service = MediaPipelineService(
            PipelineJobRepository(session), PipelineStageLogRepository(session)
        )
        assert (await routes.get_job(job.id, service, uuid4(), True)).job.job_id == job.id
        with pytest.raises(HTTPException) as refused:
            await routes.get_job(job.id, service, uuid4(), False)
    assert refused.value.status_code == 404


async def test_folders_of_jobs_no_worker_holds_are_removed(sessions, monkeypatch):
    monkeypatch.setattr(settings, "OBJECT_STORAGE_BACKEND", "s3")
    session_id = uuid4()
    await handle_content_uploaded(_uploaded(session_id), sessions)
    job = await _job(sessions, session_id)
    stray, held = uuid4(), job.id
    async with sessions() as session:
        await session.execute(
            text("update pipeline_jobs set status='RUNNING', leased_by='other', leased_at=now()")
        )
        await session.commit()
    for name in (stray, held):
        os.makedirs(os.path.join(settings.PIPELINE_WORK_ROOT, str(name)))
    await sweep_orphans(sessions)
    assert os.listdir(settings.PIPELINE_WORK_ROOT) == [str(held)]


REPORTS_LIMITS = {"stream": ("FOUND", "Heuristics.Limits.Exceeded.MaxRecursion")}


def _daemon(reply):
    """An instream that reports skipped files and answers ``reply`` for a file."""

    def instream(self, stream):
        return REPORTS_LIMITS if stream.read() == stages._SAMPLE else reply

    return instream


@pytest.mark.parametrize("reply", [{}, {"stream": ("ERROR", "size limit exceeded")}])
async def test_a_scan_without_a_clean_verdict_fails(tmp_path, monkeypatch, reply):
    import clamd

    monkeypatch.setattr(clamd.ClamdNetworkSocket, "instream", _daemon(reply))
    path = tmp_path / "f"
    path.write_bytes(b"x")
    with pytest.raises(RuntimeError):
        await stages.ClamavScanner("tcp://scanner:3310").scan(str(path))
    with pytest.raises(RuntimeError):
        await stages.ClamavScanner("").scan(str(path))


async def test_the_scanner_is_sent_the_file_at_the_configured_address(tmp_path, monkeypatch):
    import clamd

    sent = []

    def instream(self, stream):
        data = stream.read()
        if data == stages._SAMPLE:
            return REPORTS_LIMITS
        sent.append((self.host, self.port, data))
        return {"stream": ("OK", None)}

    monkeypatch.setattr(clamd.ClamdNetworkSocket, "instream", instream)
    path = tmp_path / "f"
    path.write_bytes(b"bytes")
    assert await stages.ClamavScanner("tcp://scanner:3310").scan(str(path)) is True
    assert sent == [("scanner", 3310, b"bytes")]


@needs_ffmpeg
@pytest.mark.parametrize("name", ["s.mp4", "s.mkv"])
async def test_a_sound_track_longer_than_the_picture_is_not_a_cut_file(
    sessions, s3, real_media, tmp_path, name
):
    path = tmp_path / name
    subprocess.run(  # noqa: ASYNC221 - test fixture, nothing else is waiting
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-t", "6", "-i", "testsrc=size=160x90:rate=10",
         "-f", "lavfi", "-t", "6", "-i", "sine", "-f", "lavfi", "-t", "14", "-i", "sine",
         "-map", "0:v", "-map", "1:a", "-map", "2:a", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip
    job, _ = await _upload_and_run(sessions, s3, path.read_bytes())
    assert job.status == PipelineJobStatus.COMPLETED, job.error


def _film_with_sound(path, picture, sound, *extra):
    """``picture`` seconds of video and a first sound track of ``sound`` seconds."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-t", str(picture), "-i",
         "testsrc=size=160x90:rate=10", "-f", "lavfi", "-t", str(sound), "-i", "sine",
         "-pix_fmt", "yuv420p", *extra, str(path)],
        check=True,
    )  # fmt: skip
    return path.read_bytes()


def _untagged(data):
    """The same Matroska file without its DURATION tags."""
    assert b"DURATION" in data
    return data.replace(b"DURATION", b"XURATION")


@needs_ffmpeg
@pytest.mark.parametrize(
    "case", ["no tag, long sound", "tag too long", "tag, long sound", "starts at 20s"]
)
async def test_good_mkv_films_are_not_called_incomplete(sessions, s3, real_media, tmp_path, case):
    path = tmp_path / "s.mkv"
    if case == "starts at 20s":
        body = _film_with_sound(path, 30, 30, "-output_ts_offset", "20")
    elif case == "tag too long":
        body = _film_with_sound(path, 30, 30)
        assert b"00:00:30.0" in body
        body = body.replace(b"00:00:30.0", b"00:00:45.0")
    else:
        body = _film_with_sound(path, 30, 40)
        if case == "no tag, long sound":
            body = _untagged(body)
    job, _ = await _upload_and_run(sessions, s3, body)
    assert job.status == PipelineJobStatus.COMPLETED, job.error


@needs_ffmpeg
@pytest.mark.parametrize("tagged", [True, False])
async def test_a_cut_mkv_is_refused_with_and_without_its_tag(
    sessions, s3, real_media, tmp_path, tagged
):
    body = _film_with_sound(tmp_path / "s.mkv", 60, 60)
    body = body if tagged else _untagged(body)
    job, catalog = await _upload_and_run(sessions, s3, body[: len(body) // 2])
    assert job.status == PipelineJobStatus.FAILED and "incomplete" in job.error, job.error
    assert catalog.registered == []
