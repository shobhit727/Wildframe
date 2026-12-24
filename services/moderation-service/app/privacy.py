"""The personal data moderation-service holds, and what account deletion does to it."""

from uuid import UUID

from wildframe_compliance.erasure import Anonymise, Keep, PrivacyMap

from app.models import ContentFlag, CreatorStrike

PRIVACY = PrivacyMap(
    service="moderation-service",
    rules=(
        Anonymise(
            ContentFlag,
            {"reported_by": UUID(int=0)},
            reason="the report stays for the moderation history",
            column="reported_by",
        ),
        Keep(CreatorStrike, reason="moderation record", column="creator_id"),
    ),
)
