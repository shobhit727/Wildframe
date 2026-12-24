"""The personal data notification-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, Expire, PrivacyMap

from app.models import Notification, NotificationPreference

PRIVACY = PrivacyMap(
    service="notification-service",
    rules=(Delete(Notification), Delete(NotificationPreference)),
    expiries=(Expire(Notification, "created_at", "NOTIFICATION_RETENTION_DAYS", 180),),
)
