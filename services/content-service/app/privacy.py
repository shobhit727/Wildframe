"""The personal data content-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, PrivacyMap

from app.models import ContentRating
from app.models.dsar import ContentDSARRecord
from app.models.reviews import Review

PRIVACY = PrivacyMap(
    service="content-service",
    # Titles belong to studios and are never touched.
    rules=(
        Delete(Review),
        Delete(ContentDSARRecord),
        Delete(ContentRating),
    ),
)
