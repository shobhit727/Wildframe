"""The personal data analytics-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, Expire, Keep, PrivacyMap

from app.models import ContentViewEvent, CreatorAnalyticsSnapshot, Event
from app.models.dsar import AnalyticsDSARExport
from app.models.tracking import TrackingConsent

PRIVACY = PrivacyMap(
    service="analytics-service",
    rules=(
        Delete(Event),
        Delete(ContentViewEvent, column="viewer_id"),
        Delete(AnalyticsDSARExport),
        Delete(TrackingConsent),
        Keep(
            CreatorAnalyticsSnapshot,
            reason="a creator's totals, which hold nothing about viewers",
            column="creator_id",
        ),
    ),
    expiries=(
        Expire(Event, "created_at", "ANALYTICS_EVENT_RETENTION_DAYS", 395),
        Expire(ContentViewEvent, "created_at", "ANALYTICS_EVENT_RETENTION_DAYS", 395),
    ),
)
