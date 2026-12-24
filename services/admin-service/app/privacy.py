"""The personal data admin-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Keep, PrivacyMap

from app.models import UserModeration

PRIVACY = PrivacyMap(
    service="admin-service",
    rules=(Keep(UserModeration, reason="moderation decisions are kept for safety"),),
)
