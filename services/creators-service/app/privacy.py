"""The personal data creators-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Keep, PrivacyMap

from app.models import (
    CreatorAccessEvent,
    CreatorAccount,
    CreatorCommerce,
    CreatorInvitation,
    CreatorOnboarding,
    CreatorPayout,
    CreatorPoolBalance,
    EffectiveFloor,
    Milestone,
    PayoutLedger,
)

_CONTRACT = "contract and payment record of a creator"

PRIVACY = PrivacyMap(
    service="creators-service",
    rules=(
        Keep(CreatorAccount, reason=_CONTRACT),
        Keep(CreatorOnboarding, reason=_CONTRACT),
        Keep(CreatorInvitation, reason=_CONTRACT),
        Keep(CreatorAccessEvent, reason=_CONTRACT),
        *(
            Keep(model, reason=_CONTRACT, column="creator_id")
            for model in (
                CreatorCommerce,
                CreatorPayout,
                CreatorPoolBalance,
                EffectiveFloor,
                Milestone,
                PayoutLedger,
            )
        ),
    ),
)
