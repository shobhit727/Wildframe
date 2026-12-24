"""The personal data streaming-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, Expire, PrivacyMap

from app.models import DownloadSession, PlaybackSession

PRIVACY = PrivacyMap(
    service="streaming-service",
    rules=(Delete(PlaybackSession), Delete(DownloadSession)),
    expiries=(
        Expire(PlaybackSession, "created_at", "PLAYBACK_HISTORY_RETENTION_DAYS", 730),
        Expire(DownloadSession, "created_at", "PLAYBACK_HISTORY_RETENTION_DAYS", 730),
    ),
)
