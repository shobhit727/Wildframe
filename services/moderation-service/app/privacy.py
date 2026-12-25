"""The personal data moderation-service holds, and what account deletion does to it."""

from sqlalchemy import func
from wildframe_compliance.erasure import Anonymise, Keep, PrivacyMap

from app.models import ContentFlag, CreatorStrike

PRIVACY = PrivacyMap(
    service="moderation-service",
    rules=(
        Anonymise(
            ContentFlag,
            {"reported_by": func.gen_random_uuid()},
            reason="the report stays for the moderation history",
            column="reported_by",
        ),
        Keep(CreatorStrike, reason="moderation record", column="creator_id"),
    ),
)
