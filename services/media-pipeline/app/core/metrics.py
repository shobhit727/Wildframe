"""Pipeline metrics. The alert rules in infrastructure/prometheus read these."""

from prometheus_client import Counter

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
