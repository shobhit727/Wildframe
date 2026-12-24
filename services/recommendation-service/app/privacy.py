"""The personal data recommendation-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, PrivacyMap

from app.models import Recommendation, UserPreferences

PRIVACY = PrivacyMap(
    service="recommendation-service",
    rules=(Delete(UserPreferences), Delete(Recommendation)),
)
