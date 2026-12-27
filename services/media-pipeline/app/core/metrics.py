"""Pipeline metrics. The alert rules in infrastructure/prometheus read these."""

from prometheus_client import Counter, Gauge

PIPELINE_FAILURES = Counter(
    "wildframe_pipeline_jobs_failed_total",
    "Pipeline jobs that ended in failure",
    ["stage"],
)

# Each series starts at zero, so that its first failure is an increase the alert sees.
for _stage in (
    "upload_target",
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
):
    PIPELINE_FAILURES.labels(stage=_stage)

INTERNAL_AUTH_FAILURES = Counter(
    "wildframe_pipeline_internal_auth_failures_total",
    "content-service or streaming-service refused media-pipeline's service key",
)
SCANNER_MISCONFIGURED = Counter(
    "wildframe_pipeline_scanner_misconfigured_total",
    "Jobs refused because clamd does not report the files it skips",
)
INTAKE_FAILURES = Counter(
    "wildframe_pipeline_intake_failures_total",
    "Uploaded files for which no job could be queued",
)
OLDEST_JOB_SECONDS = Gauge(
    "wildframe_pipeline_oldest_unfinished_job_seconds",
    "Age of the oldest job that is neither completed nor failed",
)
