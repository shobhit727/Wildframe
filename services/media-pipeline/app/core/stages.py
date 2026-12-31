"""Pipeline stages: a ``Stage`` port + registry + the concrete stages.

Each stage is an independently-retryable, callable unit of work. Stages are
pure-ish functions of a job's accumulated ``context`` dict: they read what
prior stages wrote and append their own outputs. This makes them:

    * composable   — wired into a list in PIPELINE_STAGES_ORDER,
    * retryable    — the orchestrator wraps each in the retry/DLQ policy,
    * testable     — call a stage directly with a context dict,
    * swappable    — a stage with a heavy external dependency (ffmpeg, clamav,
      S3) is a thin wrapper around a port, so the impl can be stubbed.

Stage port
----------
A ``Stage`` is any callable ``async (ctx) -> ctx`` plus metadata. We model it
as a small class so each stage can carry a name, the event topic it emits on
success, and whether it is "critical" (failure should fail the job rather than
be skipped). The registry maps stage name -> Stage instance.

Event topics per stage
----------------------
See ``app/core/events.py`` docstring and PRODUCT_VISION §7. Each stage emits
one success event; failures are logged and surfaced via the job's stage log and,
on retry exhaustion, the ``content.pipeline.failed`` DLQ event.
"""

from __future__ import annotations

from typing import Any

import asyncio
import hashlib
import io
import logging
import os
import zlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from app.core.catalog import Catalog, UploadTargetRefused
from app.core.metrics import SCANNER_MISCONFIGURED
from app.core.settings import settings
from app.core.security import UnsafeInput, sanitize_metadata, validate_manifest_no_origin_urls

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stage port.
# ---------------------------------------------------------------------------


class StageInputError(Exception):
    """Permanent input failure for a stage — caller-supplied data is invalid.

    The orchestrator treats this like ``PipelineNonRetryable``: the job fails
    immediately without retries. Use for traversal attempts, absolute URLs,
    or manifest validation failures that indicate a fundamental contract
    violation rather than a transient infrastructure blip.
    """


class ScannerNotSetUp(StageInputError):
    """The daemon would call a skipped file clean, so no file is scanned."""


class Stage(ABC):
    """A single, retryable pipeline stage.

    A stage mutates and returns the job's ``context`` dict. Raising any
    exception marks the stage as failed for that attempt; the orchestrator
    applies the retry/DLQ policy.
    """

    name: str = ""
    """Stable stage name (must match the key used in the registry)."""

    success_event: str = ""
    """Event topic emitted on success (``''`` = no event)."""

    critical: bool = True
    """If True, a failure at this stage can fail the job; if False, the
    orchestrator may choose to skip and continue (best-effort stages)."""

    @abstractmethod
    async def run(self, ctx: dict[str, Any]) -> dict[str, Any]:
        """Execute the stage against ``ctx`` and return the updated ctx."""
        raise NotImplementedError


# A stage may also be a plain async callable; we normalize via ``as_stage``.


def as_stage(
    name: str,
    success_event: str = "",
    critical: bool = True,
) -> Callable[[Callable], _CallableStage]:
    """Decorate an async ``(ctx) -> ctx`` function into a ``Stage``."""

    def deco(fn: Callable) -> _CallableStage:
        return _CallableStage(name=name, success_event=success_event, critical=critical, fn=fn)

    return deco


class _CallableStage(Stage):
    """Adapter that gives a plain async function the Stage shape the orchestrator expects."""

    def __init__(
        self,
        name: str,
        success_event: str,
        critical: bool,
        fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    ) -> None:
        """Store the stage name, its success event, whether it is critical, and the function to
        run."""
        self.name = name
        self.success_event = success_event
        self.critical = critical
        self._fn = fn

    async def run(self, ctx: dict[str, Any]) -> dict[str, Any]:
        return await self._fn(ctx)


# ---------------------------------------------------------------------------
# Registry.
# ---------------------------------------------------------------------------


class StageRegistry:
    """Ordered registry of stages.

    The orchestrator walks ``order`` and looks each stage up by name. Keeping
    the order explicit (rather than dict-insertion order) makes the pipeline
    definition readable and easy to reconfigure per environment.
    """

    def __init__(self) -> None:
        self._stages: dict[str, Stage] = {}
        self.order: list[str] = []

    def register(self, stage: Stage) -> None:
        if stage.name in self._stages:
            raise ValueError(f"stage {stage.name!r} already registered")
        self._stages[stage.name] = stage
        self.order.append(stage.name)

    def get(self, name: str) -> Stage:
        if name not in self._stages:
            raise KeyError(f"stage {name!r} not registered")
        return self._stages[name]

    def reset(self) -> None:
        self._stages.clear()
        self.order.clear()


# Process-wide registry singleton.
registry = StageRegistry()


# ---------------------------------------------------------------------------
# Ports for stages that touch the outside world.
#
# Each is an ABC with a sensible in-process stub. Real adapters (ffmpeg
# subprocess, clamav, S3, CDN) are wired in via dependency injection in the
# service layer / selected by settings, exactly like the uploads-service
# storage port. Stubs keep the pipeline runnable and testable with no
# binaries or network.
# ---------------------------------------------------------------------------


class VirusScanner(ABC):
    """Port: scan bytes for malware (clamav-like)."""

    @abstractmethod
    async def scan(self, path: str) -> bool:
        """Return True if ``path`` is clean, False if infected."""
        raise NotImplementedError


class StubVirusScanner(VirusScanner):
    """Always-clean scanner (default)."""

    async def scan(self, path: str) -> bool:
        return True


TOO_LARGE = "The file is too large to be scanned"
NOT_FULLY_SCANNED = "The file could not be scanned completely, so it was refused"
SCANNER_NOT_SET_UP = "The virus scanner is not set up to report skipped files"
STREAM_LIMIT_TOO_SMALL = (
    "The virus scanner is not set up for files of this size (its StreamMaxLength is too small)"
)
ENCRYPTED = "The file is encrypted or password-protected, so it could not be scanned"
_LIMIT_HIT = "Heuristics.Limits.Exceeded"
_ENCRYPTED_HIT = "Heuristics.Encrypted"


def _over_limit_sample() -> bytes:
    """A tiny stream compressed inside itself far deeper than any MaxRecursion.

    Only ever created and sent to clamd; nothing here unpacks anything.
    """
    data = b"wildframe scanner check"
    for _ in range(100):
        layer = zlib.compressobj(wbits=31)  # with the gzip header clamd looks for
        data = layer.compress(data) + layer.flush()
    return data


_SAMPLE = _over_limit_sample()


class ClamavScanner(VirusScanner):
    """Real clamd-backed scanner. Lazy-imports clamd.

    ``address`` is ``unix:/path`` (clamd reads the file itself) or
    ``tcp://host:port`` (the bytes are sent to it). Anything that is not an
    explicit clean verdict on the whole file raises.

    clamd answers OK for a file it skipped or cut short at one of its limits
    unless ``AlertExceedsMax`` is on. So before every scan the daemon has to
    prove it is on by flagging a sample that exceeds a limit.
    """

    def __init__(
        self,
        address: str | None = None,
        socket_path: str = "/var/run/clamav/clamd.ctl",
        max_bytes: int | None = None,
    ) -> None:
        """Store where clamd listens and the largest file size to scan. Defaults come from
        settings."""
        self.address = f"unix:{socket_path}" if address is None else address
        self.socket_path = self.address.removeprefix("unix:")
        self.max_bytes = settings.PIPELINE_MAX_SCAN_BYTES if max_bytes is None else max_bytes

    def _client(self) -> Any:
        """Create a clamd connection: a Unix socket path, or a TCP host and port. Bad addresses
        raise."""
        import clamd  # type: ignore

        if self.address.startswith("unix:"):
            return clamd.ClamdUnixSocket(self.socket_path)
        host, _, port = self.address.removeprefix("tcp://").rpartition(":")
        if not self.address.startswith("tcp://") or not host or not port.isdigit():
            raise RuntimeError("CLAMAV_ADDRESS must be unix:/path or tcp://host:port")
        return clamd.ClamdNetworkSocket(host, int(port))

    def _prove_limits_are_reported(self) -> None:
        """Scan a sample that is over a clamd limit. If clamd does not flag it, every scan would be
        unsafe.

        A missing flag counts as a misconfiguration: the metric is raised and ScannerNotSetUp is
        thrown."""
        result = self._client().instream(io.BytesIO(_SAMPLE)) or {}
        found = [str(status[1]) for status in result.values() if status[0] == "FOUND"]
        if not any(name.startswith(_LIMIT_HIT) for name in found):
            SCANNER_MISCONFIGURED.inc()
            raise ScannerNotSetUp(SCANNER_NOT_SET_UP)

    def _scan(self, path: str) -> Any:
        """The blocking scan call (run in a thread). Checks the setup first, then asks clamd.

        Over TCP the file is streamed; if clamd hangs up because the file is too long, the setup is
        checked again and the job gets ScannerNotSetUp."""
        import clamd

        self._prove_limits_are_reported()
        if self.address.startswith("unix:"):
            return self._client().scan(path)
        client = self._client()
        try:
            with open(path, "rb") as stream:
                return client.instream(stream)
        except (BrokenPipeError, ConnectionResetError, clamd.BufferTooLongError):
            # The daemon hung up on the file. If it still answers, the file is
            # over its StreamMaxLength; if not, this raises and the job retries.
            self._prove_limits_are_reported()
            SCANNER_MISCONFIGURED.inc()
            raise ScannerNotSetUp(STREAM_LIMIT_TOO_SMALL) from None

    async def scan(self, path: str) -> bool:
        """Return True if the file is clean, False if infected.

        Too large, incomplete or encrypted files raise StageInputError, so the job fails without
        retries. Any answer other than a clear OK or FOUND is an error and is retried."""
        if os.path.getsize(path) > self.max_bytes:
            raise StageInputError(TOO_LARGE)
        result = await asyncio.to_thread(self._scan, path)
        if not result:
            raise RuntimeError(f"clamd did not scan {path!r}: result is empty")
        # result == {path: ('FOUND', name)} or {path: ('OK', None)}
        for status in result.values():
            code = status[0] if status else None
            if code == "FOUND":
                if str(status[1]).startswith(_LIMIT_HIT):
                    raise StageInputError(NOT_FULLY_SCANNED)
                if str(status[1]).startswith(_ENCRYPTED_HIT):
                    raise StageInputError(ENCRYPTED)
                return False
            if code != "OK":
                raise RuntimeError(f"clamd scan of {path!r} returned {status!r}")
        return True


class MetadataExtractor(ABC):
    """Port: extract media metadata (ffprobe-like)."""

    @abstractmethod
    async def extract(
        self,
        path: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Read duration, size, codecs and subtitle presence from the file. Returns a dict."""
        raise NotImplementedError


class StubMetadataExtractor(MetadataExtractor):
    """Stand-in for real metadata reading: always returns the same placeholder values."""

    async def extract(self, path: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Return fixed placeholder metadata. The file is not opened."""
        return {
            "duration_seconds": 0,
            "width": 0,
            "height": 0,
            "video_codec": "unknown",
            "audio_codecs": [],
            "has_subtitle_streams": False,
        }


class ThumbnailGenerator(ABC):
    """Port: generate poster/thumbnails (ffmpeg-like)."""

    @abstractmethod
    async def generate(
        self,
        path: str,
        out_dir: str,
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """Write poster images into out_dir and return their paths."""
        raise NotImplementedError


class StubThumbnailGenerator(ThumbnailGenerator):
    async def generate(self, path: str, out_dir: str, *, timeout: float | None = None) -> list[str]:
        return [f"{out_dir}/poster.jpg"]


class MultiBitrateEncoder(ABC):
    """Port: ffmpeg multi-bitrate encode."""

    @abstractmethod
    async def encode(
        self,
        path: str,
        out_dir: str,
        bitrates: list[int],
        *,
        timeout: float | None = None,
        cpu_threads: int | None = None,
        max_output_bytes: int | None = None,
    ) -> dict[int, str]:
        """Return bitrate_kbps -> output path."""
        raise NotImplementedError


class StubMultiBitrateEncoder(MultiBitrateEncoder):
    """Stand-in encoder: it only names the output files and encodes nothing."""

    async def encode(
        self,
        path: str,
        out_dir: str,
        bitrates: list[int],
        *,
        timeout: float | None = None,
        cpu_threads: int | None = None,
        max_output_bytes: int | None = None,
    ) -> dict[int, str]:
        """Return made-up output paths, one per bitrate. No file is written."""
        return {br: f"{out_dir}/v_{br}.mp4" for br in bitrates}


class Packager(ABC):
    """Port: package encoded outputs into HLS / DASH."""

    @abstractmethod
    async def package_hls(
        self,
        inputs: dict[int, str],
        out_dir: str,
        *,
        timeout: float | None = None,
    ) -> str:
        """Write the HLS playlist for the encoded outputs and return its path."""
        raise NotImplementedError

    @abstractmethod
    async def package_dash(
        self,
        inputs: dict[int, str],
        out_dir: str,
        *,
        timeout: float | None = None,
    ) -> str:
        """Write the DASH manifest for the encoded outputs and return its path."""
        raise NotImplementedError


class StubPackager(Packager):
    """Stand-in packager: returns made-up playlist and manifest paths without writing files."""

    async def package_hls(
        self, inputs: dict[int, str], out_dir: str, *, timeout: float | None = None
    ) -> str:
        return f"{out_dir}/master.m3u8"

    async def package_dash(
        self, inputs: dict[int, str], out_dir: str, *, timeout: float | None = None
    ) -> str:
        return f"{out_dir}/manifest.mpd"


class ObjectStorage(ABC):
    """Port: upload packaged artifacts to object storage (S3-like).

    ``durable`` is the contract the orchestrator completes a job on. It is True
    only when :meth:`upload` actually puts the bytes somewhere that outlives the
    job sandbox, so the pipeline may then report ``COMPLETED`` and remove its
    temp directories. In-process stubs leave it False: they fabricate a URI and
    copy nothing, which makes the job sandbox the only copy of the media
    (#1000).
    """

    durable: bool = False

    async def download(self, storage_key: str, local_path: str) -> None:
        """Fetch an uploaded file. The stubs have nothing to fetch."""
        return None

    @abstractmethod
    async def upload(self, local_path: str, storage_key: str) -> str:
        """Return the storage URI."""
        raise NotImplementedError


class StubObjectStorage(ObjectStorage):
    """Fabricates storage URIs. Stores nothing, so ``durable`` stays False."""

    async def upload(self, local_path: str, storage_key: str) -> str:
        return f"s3://wildframe-media/{storage_key}"


class CDN(ABC):
    """Port: invalidate a CDN path."""

    @abstractmethod
    async def invalidate(self, path: str) -> None:
        raise NotImplementedError


class StubCDN(CDN):
    async def invalidate(self, path: str) -> None:
        logger.info("stub CDN invalidate: %s", path)


class CloudFrontCDN(CDN):
    """CloudFront invalidation adapter (#495).

    Requires boto3 and AWS credentials with cloudfront:CreateInvalidation permission.
    Distribution ID is read from settings.CLOUDFRONT_DISTRIBUTION_ID.
    """

    def __init__(self, distribution_id: str | None = None, region: str | None = None):
        self.distribution_id = distribution_id
        self.region = region or "us-east-1"

    async def invalidate(self, path: str) -> None:
        """Ask CloudFront to drop its cached copies of ``path``. Does nothing without a distribution
        id.

        A failure is logged and raised again, so the cdn_invalidate stage is retried."""
        if not self.distribution_id:
            logger.warning(
                "CloudFront distribution ID not configured; skipping invalidation for %s", path
            )
            return
        try:
            import boto3

            client = boto3.client("cloudfront", region_name=self.region)
            # Ensure path starts with /
            if not path.startswith("/"):
                path = f"/{path}"
            caller_ref = f"wildframe-{path}-{int(asyncio.get_event_loop().time())}"
            await asyncio.to_thread(
                client.create_invalidation,
                DistributionId=self.distribution_id,
                InvalidationBatch={
                    "Paths": {"Quantity": 1, "Items": [path]},
                    "CallerReference": caller_ref,
                },
            )
            logger.info(
                "CloudFront invalidation created for %s (dist=%s)", path, self.distribution_id
            )
        except Exception as exc:
            logger.exception("CloudFront invalidation failed for %s: %s", path, exc)
            raise


# ---------------------------------------------------------------------------
# Concrete stages.
#
# Each is a plain async ``(ctx) -> ctx`` function decorated with ``as_stage``.
# They read inputs from ``ctx`` (populated by prior stages) and write their
# outputs back. External work goes through the ports above, which are read from
# ``ctx`` (injected by the orchestrator) so tests can pass stubs.
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _work_dir(ctx: dict[str, Any], *parts: str) -> str:
    """Return a per-job, per-stage working directory under the work root."""
    root = ctx.get("work_root", "/tmp/wildframe/work")
    base = os.path.join(root, str(ctx["job_id"]))
    if parts:
        return os.path.join(base, *parts)
    return base


def _sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


# All renditions of one second of 1080p video, measured in CPU-seconds, and the
# margin allowed on top before a film is judged stuck.
_CPU_SECONDS_PER_SECOND = 4.3
_TIME_MARGIN = 3.0


def processing_budget(metadata: dict[str, Any], threads: int) -> float:
    """Seconds one stage may take: grows with the film's length and frame size."""
    duration = metadata.get("duration_seconds") or 0.0
    pixels = (metadata.get("width") or 1920) * (metadata.get("height") or 1080)
    scale = max(0.25, pixels / (1920 * 1080))
    needed = duration * scale * _CPU_SECONDS_PER_SECOND * _TIME_MARGIN / max(1, threads)
    return max(settings.PIPELINE_STAGE_TIMEOUT_SECONDS, needed)


def _quarantine_path(ctx: dict[str, Any], storage_key: str) -> str:
    """Derive the quarantine local path from a sanitized storage key segment."""
    root = ctx.get("quarantine_root", "/tmp/wildframe/quarantine")
    # The storage key is already sanitized by the service layer; use its
    # basename as the local filename (no directories in the key).
    safe_name = os.path.basename(storage_key) or "source"
    return os.path.join(root, str(ctx["job_id"]), safe_name)


@as_stage(name="quarantine_store", success_event="content.quarantined")
async def quarantine_store(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 1: move the uploaded bytes into an isolated quarantine area.

    Input:  ctx["storage_key"]  — key the uploads-service stored the object at.
    Output: ctx["quarantine_path"] — local path the bytes now live at.
    """
    storage_key = ctx["storage_key"]
    quarantine_path = _quarantine_path(ctx, storage_key)
    storage: ObjectStorage | None = ctx.get("object_storage")
    if storage is not None and storage.durable:
        if storage_key != f"uploads/{ctx['upload_session_id']}/final":
            raise StageInputError("storage_key is not this upload session's object")
        await storage.download(storage_key, quarantine_path)
        ctx["sha256"] = await asyncio.to_thread(_sha256, quarantine_path)
    ctx["quarantine_path"] = quarantine_path
    logger.info("quarantined %s -> %s", storage_key, quarantine_path)
    return ctx


@as_stage(name="virus_scan", success_event="content.scanned")
async def virus_scan(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 2: malware-scan the quarantined bytes.

    Uses the ``virus_scanner`` port from ctx. Raises if infected (which the
    orchestrator treats as a non-retryable failure -> DLQ).
    """
    scanner: VirusScanner = ctx["virus_scanner"]
    clean = await scanner.scan(ctx["quarantine_path"])
    ctx["scan_clean"] = clean
    if not clean:
        logger.warning("virus detected in %s (job %s)", ctx["quarantine_path"], ctx["job_id"])
        raise StageInputError("virus detected: the file was rejected by the scan")
    return ctx


@as_stage(name="metadata_extract", success_event="content.metadata_extracted")
async def metadata_extract(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 3: extract technical metadata (resolution, codecs, duration).

    The extractor's output is sanitized and clamped to resource ceilings so
    untrusted probe data cannot influence downstream decisions (#287, #288).
    """
    extractor: MetadataExtractor = ctx["metadata_extractor"]
    try:
        raw = await extractor.extract(ctx["quarantine_path"], timeout=ctx.get("stage_timeout"))
    except UnsafeInput as exc:
        raise StageInputError(str(exc)) from exc
    ctx["metadata"] = sanitize_metadata(raw)
    ctx["stage_timeout"] = processing_budget(ctx["metadata"], settings.PIPELINE_MAX_CPU_THREADS)
    return ctx


@as_stage(
    name="thumbnail_generate",
    success_event="content.thumbnailed",
    critical=False,
)
async def thumbnail_generate(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 4: generate poster/thumbnails (best-effort)."""
    gen: ThumbnailGenerator = ctx["thumbnail_generator"]
    out_dir = _work_dir(ctx, "thumbs")
    ctx["thumbnails"] = await gen.generate(
        ctx["quarantine_path"],
        out_dir,
        timeout=ctx.get("stage_timeout"),
    )
    return ctx


@as_stage(
    name="audio_extract",
    success_event="content.audio_extracted",
    critical=False,
)
async def audio_extract(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 5: extract audio tracks (best-effort)."""
    ctx["audio_tracks"] = [_work_dir(ctx, "audio_en.m4a")]
    return ctx


@as_stage(
    name="subtitle_extract",
    success_event="content.subtitle_extracted",
    critical=False,
)
async def subtitle_extract(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 6: extract subtitle tracks (best-effort)."""
    ctx["subtitle_tracks"] = [_work_dir(ctx, "subs_en.vtt")]
    return ctx


@as_stage(name="ffmpeg_multi_bitrate_encode", success_event="content.encoded")
async def ffmpeg_multi_bitrate_encode(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 7: multi-bitrate encode via ffmpeg.

    Output: ctx["encoded"] = {bitrate_kbps: path}.
    """
    encoder: MultiBitrateEncoder = ctx["encoder"]
    out_dir = _work_dir(ctx, "encoded")
    bitrates = ctx.get("bitrates", [400, 800, 1200, 2400, 4800])
    try:
        ctx["encoded"] = await encoder.encode(
            ctx["quarantine_path"],
            out_dir,
            bitrates,
            timeout=ctx.get("stage_timeout"),
            cpu_threads=ctx.get("cpu_threads"),
            max_output_bytes=ctx.get("max_output_bytes"),
        )
    except UnsafeInput as exc:
        raise StageInputError(str(exc)) from exc
    await _require_full_length(ctx)
    return ctx


async def _require_full_length(ctx: dict[str, Any]) -> None:
    """Every rendition's picture is as long as the source's, or the file is cut short."""

    # Picture against picture where the source states its picture's length,
    # otherwise whole file against whole file.
    source = ctx.get("metadata") or {}
    picture = bool(source.get("video_duration_seconds"))
    key = "video_duration_seconds" if picture else "duration_seconds"
    expected = float(source.get(key) or 0.0)
    extractor: MetadataExtractor = ctx["metadata_extractor"]
    for path in ctx["encoded"].values():
        if not os.path.isfile(path):
            continue
        probe = await extractor.extract(path)
        found = float(probe.get(key) or probe.get("duration_seconds") or 0.0)
        if found < expected - max(2.0, expected * 0.02):
            raise StageInputError(
                f"The file is incomplete: it declares {expected:.0f}s "
                f"but only {found:.0f}s could be read"
            )


@as_stage(name="hls_package", success_event="content.packaged")
async def hls_package(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 8a: package encoded outputs into HLS.

    Validates the generated manifest contains no absolute origin URLs (#283).
    """
    packager: Packager = ctx["packager"]
    out_dir = _work_dir(ctx, "hls")
    hls_url = await packager.package_hls(
        ctx["encoded"],
        out_dir,
        timeout=ctx.get("stage_timeout"),
    )
    # Defense in depth: if the packager produced a real file, validate it.
    if os.path.isfile(hls_url):
        validate_manifest_no_origin_urls(hls_url)
    ctx["hls_url"] = hls_url
    return ctx


@as_stage(name="dash_package", success_event="")
async def dash_package(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 8b: package encoded outputs into DASH.

    No separate success event — packaging is reported as a single
    ``content.packaged`` event emitted by the orchestrator once both manifests
    exist.
    """
    packager: Packager = ctx["packager"]
    out_dir = _work_dir(ctx, "dash")
    dash_url = await packager.package_dash(
        ctx["encoded"],
        out_dir,
        timeout=ctx.get("stage_timeout"),
    )
    if os.path.isfile(dash_url):
        validate_manifest_no_origin_urls(dash_url)
    ctx["dash_url"] = dash_url
    return ctx


@as_stage(name="s3_upload", success_event="content.uploaded_to_storage")
async def s3_upload(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 9: upload HLS + DASH artifacts to object storage."""
    storage: ObjectStorage = ctx["object_storage"]
    job_id = ctx["job_id"]
    stored: dict[str, str] = {}
    for kind, url_key, manifest in (
        ("hls", "hls_url", "master.m3u8"),
        ("dash", "dash_url", "manifest.mpd"),
    ):
        local = ctx[url_key]
        prefix = f"media/{job_id}/{kind}"
        if storage.durable:
            # Playlists are useless without their segments: store the directory.
            directory = os.path.dirname(local)
            for name in sorted(os.listdir(directory)):
                if name != manifest:
                    await storage.upload(os.path.join(directory, name), f"{prefix}/{name}")
        # The entry manifest goes last, once everything it names is there.
        stored[kind] = await storage.upload(local, f"{prefix}/{manifest}")
    ctx["storage"] = stored
    return ctx


@as_stage(name="cdn_invalidate", success_event="content.cdn_invalidated")
async def cdn_invalidate(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 10: purge CDN caches so the new media is served."""
    cdn: CDN = ctx["cdn"]
    await cdn.invalidate(f"/media/{ctx['job_id']}/*")
    ctx["cdn_invalidated_at"] = _now_iso()
    return ctx


@as_stage(name="register_playback", success_event="")
async def register_playback(ctx: dict[str, Any]) -> dict[str, Any]:
    """Stage 11: register the stored media for playback for approval."""
    storage: ObjectStorage = ctx["object_storage"]
    creator_id = ctx.get("_creator_id")
    if not storage.durable or not creator_id:
        logger.warning("job %s: nothing playable to register", ctx["job_id"])
        return ctx
    catalog: Catalog = ctx["catalog"]
    uploaded_at = ctx.get("uploaded_at") or _now_iso()
    content_id, episode_id = ctx["content_id"], ctx.get("episode_id")
    try:
        await catalog.check_target(content_id, episode_id, creator_id)
        await catalog.register(
            content_id=content_id,
            episode_id=episode_id,
            creator_id=creator_id,
            job_id=ctx["job_id"],
            hls_master_key=f"media/{ctx['job_id']}/hls/master.m3u8",
            upload_id=ctx["upload_session_id"],
            sha256=ctx["sha256"],
            uploaded_at=uploaded_at,
        )
    except UploadTargetRefused as exc:
        raise StageInputError(str(exc)) from exc
    return ctx


# ---------------------------------------------------------------------------
# Default wiring: register the canonical stage order into the registry.
# ---------------------------------------------------------------------------

DEFAULT_STAGE_ORDER: list[str] = [
    "quarantine_store",
    "virus_scan",
    "metadata_extract",
    "thumbnail_generate",
    "audio_extract",
    "subtitle_extract",
    "ffmpeg_multi_bitrate_encode",
    "hls_package",
    "dash_package",
    "s3_upload",
    "cdn_invalidate",
    "register_playback",
]


def install_default_stages() -> None:
    """Register the canonical stages into the process-wide registry.

    Idempotent: clears first so re-calls (e.g. in tests) don't double-register.
    """
    registry.reset()
    registry.register(quarantine_store)
    registry.register(virus_scan)
    registry.register(metadata_extract)
    registry.register(thumbnail_generate)
    registry.register(audio_extract)
    registry.register(subtitle_extract)
    registry.register(ffmpeg_multi_bitrate_encode)
    registry.register(hls_package)
    registry.register(dash_package)
    registry.register(s3_upload)
    registry.register(cdn_invalidate)
    registry.register(register_playback)


# Auto-install at import time so the orchestrator can rely on the registry
# being populated. Tests can call ``install_default_stages()`` again to reset.
install_default_stages()
