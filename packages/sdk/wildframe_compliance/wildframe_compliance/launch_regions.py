"""Per-country settings for the countries the service is offered in.

One entry per country, so that a rule changes here and not in service code.
A country without an entry is closed: callers must refuse, never guess.
"""

from dataclasses import dataclass, replace
from datetime import date

TEEN_MIN_AGE = 13

# What can show that a viewer is an adult, as stored in ``adult_evidence``.
SELF_DECLARED = "self_declared"
PAYMENT_DEBIT = "payment_debit"
PAYMENT_PREPAID = "payment_prepaid"
PAYMENT_UNKNOWN = "payment_unknown"
PAYMENT_CREDIT = "payment_credit"
ID_CHECK = "id_check"


@dataclass(frozen=True)
class LaunchRegion:
    rating_system: str
    # Any one of these opens 18+ titles. Empty: 18+ titles are hidden here.
    adult_title_evidence: frozenset[str] = frozenset({PAYMENT_CREDIT, ID_CHECK})
    teen_min_age: int = TEEN_MIN_AGE
    # From this date a teen profile also needs an identity check.
    teen_needs_id_check_from: date | None = None
    teen_optional_processing: str = "never"


_EU = LaunchRegion(rating_system="OWN_AGE_LABEL")
_EU_STATES = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE"

LAUNCH_REGIONS: dict[str, LaunchRegion] = {
    **dict.fromkeys(_EU_STATES.split(), _EU),
    "DE": replace(_EU, rating_system="FSK", adult_title_evidence=frozenset()),
    "IN": LaunchRegion(
        rating_system="IN_IT_RULES",
        adult_title_evidence=frozenset(),
        teen_needs_id_check_from=date(2027, 5, 13),
    ),
    "US": LaunchRegion(rating_system="TVPG_MPA"),
    "GB": LaunchRegion(rating_system="OWN_AGE_LABEL"),
    "AU": LaunchRegion(rating_system="ACB"),
}


def launch_region(country: str | None) -> LaunchRegion | None:
    """The settings for an ISO 3166-1 alpha-2 code, or ``None`` when closed."""
    return LAUNCH_REGIONS.get((country or "").strip().upper())
