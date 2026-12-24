"""The personal data uploads-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Keep, PrivacyMap

from app.models import UploadSession

PRIVACY = PrivacyMap(
    service="uploads-service",
    rules=(
        Keep(
            UploadSession,
            reason="record of where studio content came from",
            column="creator_id",
        ),
    ),
)
