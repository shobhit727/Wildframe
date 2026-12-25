"""The personal data user-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Anonymise, Delete, PrivacyMap, Rule

from app.models import (
    UserDevice,
    UserPreference,
    UserProfile,
    UserSubscriptionProfile,
)
from app.models.child_account import ChildAccount
from app.models.dsar import DSARRequest
from app.models.privacy import UserConsentRecord


def account_profile_rules() -> tuple[Rule, ...]:
    """THE hook for everything that lives inside an account.

    Teen profiles (13 to 17) belong to an adult's account and must go (and be
    exported) with it: when a profile table is added, add its rules here.

    Today the only such rows are parent/child links. A linked child has its own
    sign-in, which this does not delete: nothing yet proves such a link well
    enough to remove another person's account on the strength of it.
    """
    return (
        Delete(ChildAccount, column="parent_user_id"),
        Delete(ChildAccount, column="child_user_id"),
    )


PRIVACY = PrivacyMap(
    service="user-service",
    rules=(
        *account_profile_rules(),
        Delete(UserProfile),
        Delete(UserDevice),
        Delete(UserPreference),
        Delete(UserSubscriptionProfile),
        Delete(DSARRequest),
        Anonymise(
            UserConsentRecord,
            {"ip_address": None, "user_agent": None},
            reason="proof of what was consented to; the id no longer leads to a person",
        ),
    ),
)
