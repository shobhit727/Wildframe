"""A file the scanner did not look at completely never counts as clean.

Runs a real clamd with small limits; skipped where clamd is not installed.
"""

# covers: media-pipeline | virus_scan | security

import os
import shutil
import socket
import subprocess
import time
from uuid import uuid4

import pytest

from app.core import stages
from app.core.settings import settings
from app.models import PipelineJobStatus
from app.services import MediaPipelineService
from tests import test_ingest, test_ingest_limits

# Fixtures and helpers of the whole-job tests.
s3, s3_url, sessions = test_ingest.s3, test_ingest.s3_url, test_ingest.sessions
fresh_counters = test_ingest_limits.fresh_counters
_video, _upload_and_run = test_ingest_limits._video, test_ingest_limits._upload_and_run

CLAMD = shutil.which("clamd") or shutil.which("clamd", path="/usr/sbin")
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not (CLAMD and shutil.which("ffmpeg")), reason="needs clamd and ffmpeg"),
]

MARKER = b"WILDFRAME-SCAN-TEST-MARKER"


@pytest.fixture
def clamd_server(tmp_path_factory):
    """Start clamd with the given extra settings; returns its two addresses."""
    started = []

    def start(*lines, at=None):
        root = tmp_path_factory.mktemp("clamd")
        (root / "db").mkdir()
        (root / "db" / "test.ndb").write_text(f"Wildframe.Test:0:*:{MARKER.hex()}\n")
        if at is None:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            # Unix socket paths are limited to about 100 bytes, so keep it short.
            sock = f"/tmp/wf-clamd-{uuid4().hex[:8]}.ctl"
        else:
            port, sock = at
        config = [
            f"LocalSocket {sock}",
            f"TCPSocket {port}",
            "TCPAddr 127.0.0.1",
            f"DatabaseDirectory {root / 'db'}",
            "Foreground yes",
            f"TemporaryDirectory {root}",
            *([f"User {os.environ.get('USER', 'root')}"] if os.getuid() == 0 else []),
            *lines,
        ]
        (root / "clamd.conf").write_text("\n".join(config) + "\n")
        process = subprocess.Popen(
            [CLAMD, "-c", str(root / "clamd.conf")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        started.append((process, port, sock))
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert process.poll() is None, "clamd did not start"
                time.sleep(0.2)
        return {"unix": f"unix:{sock}", "tcp": f"tcp://127.0.0.1:{port}"}

    def stop():
        process, port, sock = started.pop()
        process.terminate()
        process.wait(timeout=30)
        if os.path.exists(sock):
            os.remove(sock)
        return port, sock

    def restart(*lines):
        start(*lines, at=stop())

    start.restart = restart
    yield start
    while started:
        stop()


@pytest.fixture
def film(tmp_path):
    """A small film with the test signature appended."""
    path = tmp_path / "film.mp4"
    _video(path, 2)
    return path


def _padded(source, path, megabytes, marker=b""):
    path.write_bytes(source + os.urandom(megabytes * 1024 * 1024) + marker)
    return path


LIMITS = ["MaxFileSize 1M", "MaxScanSize 1M", "StreamMaxLength 20M"]
REPORTING = ["AlertExceedsMax yes"]


@pytest.mark.parametrize("transport", ["unix", "tcp"])
async def test_a_file_above_the_daemons_limit_is_refused(clamd_server, film, tmp_path, transport):
    address = clamd_server(*LIMITS, *REPORTING)[transport]
    scanner = stages.ClamavScanner(address)
    assert await scanner.scan(str(film)) is True
    big = _padded(film.read_bytes(), tmp_path / "big.mp4", 3, MARKER)
    with pytest.raises(stages.StageInputError, match="could not be scanned completely"):
        await scanner.scan(str(big))


@pytest.mark.parametrize("transport", ["unix", "tcp"])
async def test_nothing_is_scanned_when_skipped_files_are_not_reported(
    clamd_server, film, transport
):
    address = clamd_server(*LIMITS)[transport]
    with pytest.raises(stages.ScannerNotSetUp):
        await stages.ClamavScanner(address).scan(str(film))


async def test_a_scan_that_runs_out_of_time_is_refused(clamd_server, film, tmp_path):
    address = clamd_server("MaxScanTime 20", "StreamMaxLength 200M", *REPORTING)["unix"]
    big = _padded(film.read_bytes(), tmp_path / "slow.mp4", 150, MARKER)
    with pytest.raises(stages.StageInputError, match="could not be scanned completely"):
        await stages.ClamavScanner(address).scan(str(big))


async def test_a_found_signature_is_still_a_virus(clamd_server, film):
    address = clamd_server(*REPORTING)["tcp"]
    film.write_bytes(film.read_bytes() + MARKER)
    assert await stages.ClamavScanner(address).scan(str(film)) is False


@pytest.mark.parametrize("transport", ["unix", "tcp"])
async def test_a_daemon_restarted_without_the_setting_is_noticed_at_once(
    clamd_server, film, tmp_path, transport
):
    addresses = clamd_server(*LIMITS, *REPORTING)
    scanner = stages.ClamavScanner(addresses[transport])
    assert await scanner.scan(str(film)) is True
    clamd_server.restart(*LIMITS)
    big = _padded(film.read_bytes(), tmp_path / "big.mp4", 3, MARKER)
    with pytest.raises(stages.ScannerNotSetUp):
        await scanner.scan(str(big))


async def test_a_password_protected_archive_alert_is_not_called_a_virus(tmp_path, monkeypatch):
    import clamd

    def instream(self, stream):
        if stream.read() == stages._SAMPLE:
            return {"stream": ("FOUND", "Heuristics.Limits.Exceeded.MaxRecursion")}
        return {"stream": ("FOUND", "Heuristics.Encrypted.Zip")}

    monkeypatch.setattr(clamd.ClamdNetworkSocket, "instream", instream)
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises(stages.StageInputError, match="password-protected"):
        await stages.ClamavScanner("tcp://scanner:3310").scan(str(tmp_path / "f"))


@pytest.fixture
def real_scan(monkeypatch, clamd_server):
    """Whole jobs with ffmpeg and the given clamd."""
    monkeypatch.setattr(settings, "MEDIA_PIPELINE_ADAPTERS", "ffmpeg")

    def start(transport, *lines):
        address = clamd_server(*lines)[transport]
        monkeypatch.setattr(settings, "CLAMAV_ADDRESS", address)

    return start


@pytest.mark.parametrize(
    "transport,lines,reason",
    [
        ("unix", [*LIMITS, *REPORTING], stages.NOT_FULLY_SCANNED),
        ("tcp", [*LIMITS, *REPORTING], stages.NOT_FULLY_SCANNED),
        ("unix", ["MaxScanTime 20", *REPORTING], stages.NOT_FULLY_SCANNED),
        ("unix", LIMITS, stages.SCANNER_NOT_SET_UP),
        ("tcp", LIMITS, stages.SCANNER_NOT_SET_UP),
    ],
)
async def test_a_job_whose_file_was_not_scanned_registers_nothing(
    sessions, s3, film, tmp_path, real_scan, transport, lines, reason
):
    real_scan(transport, "StreamMaxLength 200M", *[x for x in lines if "Stream" not in x])
    size = 150 if "MaxScanTime 20" in lines else 3
    big = _padded(film.read_bytes(), tmp_path / "big.mp4", size, MARKER)
    job, catalog = await _upload_and_run(sessions, s3, big.read_bytes())
    assert job.status == PipelineJobStatus.FAILED and reason in job.error
    assert "virus detected" not in job.error
    assert catalog.registered == []
    assert len(await test_ingest_limits._logs(sessions, job, "virus_scan")) == 1  # no retry


async def test_files_too_large_to_scan_never_stop_the_next_one(
    sessions, s3, film, tmp_path, real_scan, monkeypatch
):
    real_scan("tcp", *REPORTING)
    monkeypatch.setattr(settings, "PIPELINE_MAX_SCAN_BYTES", film.stat().st_size + 1024)
    big = _padded(film.read_bytes(), tmp_path / "big.mp4", 1)
    for _ in range(settings.PIPELINE_CIRCUIT_BREAKER_THRESHOLD + 1):
        job, _catalog = await _upload_and_run(sessions, s3, big.read_bytes())
        assert job.status == PipelineJobStatus.FAILED and stages.TOO_LARGE in job.error
    assert not MediaPipelineService._circuit_breaker["virus_scan"]
    job, catalog = await _upload_and_run(sessions, s3, film.read_bytes())
    assert job.status == PipelineJobStatus.COMPLETED, job.error
    assert catalog.registered


async def test_a_daemon_with_a_smaller_stream_limit_is_a_set_up_fault(
    sessions, s3, film, tmp_path, real_scan
):
    real_scan("tcp", "StreamMaxLength 2M", *REPORTING)
    big = _padded(film.read_bytes(), tmp_path / "big.mp4", 8)
    for _ in range(settings.PIPELINE_CIRCUIT_BREAKER_THRESHOLD + 1):
        job, _catalog = await _upload_and_run(sessions, s3, big.read_bytes())
        assert job.status == PipelineJobStatus.FAILED
        assert stages.STREAM_LIMIT_TOO_SMALL in job.error
    assert not MediaPipelineService._circuit_breaker["virus_scan"]
    job, _catalog = await _upload_and_run(sessions, s3, film.read_bytes())
    assert job.status == PipelineJobStatus.COMPLETED, job.error
