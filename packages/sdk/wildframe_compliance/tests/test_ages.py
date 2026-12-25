"""Ages at birthdays and month ends, and the per-country settings."""

from datetime import date

import pytest

from wildframe_compliance.ages import age_from_month, age_on
from wildframe_compliance.launch_regions import LAUNCH_REGIONS, launch_region


@pytest.mark.parametrize(
    "born,today,age",
    [
        (date(2009, 6, 15), date(2027, 6, 14), 17),
        (date(2009, 6, 15), date(2027, 6, 15), 18),
        (date(2009, 1, 31), date(2027, 1, 30), 17),
        (date(2009, 1, 31), date(2027, 1, 31), 18),
        (date(2009, 12, 31), date(2027, 1, 1), 17),
        (date(2008, 2, 29), date(2026, 2, 28), 17),
        (date(2008, 2, 29), date(2026, 3, 1), 18),
        (date(2008, 2, 29), date(2028, 2, 29), 20),
    ],
)
def test_age_from_a_birth_date(born, today, age):
    assert age_on(born, today) == age


@pytest.mark.parametrize(
    "today,age",
    [
        (date(2027, 5, 31), 13),
        (date(2027, 6, 1), 13),
        (date(2027, 6, 30), 13),
        (date(2027, 7, 1), 14),
    ],
)
def test_the_birth_month_counts_as_not_yet_passed(today, age):
    assert age_from_month(2013, 6, today) == age


def test_adult_titles_stay_hidden_in_india_and_germany():
    closed = {code for code, region in LAUNCH_REGIONS.items() if not region.adult_title_evidence}
    assert closed == {"IN", "DE"}
    assert launch_region("gb").adult_title_evidence == {"payment_credit", "id_check"}
    assert len(LAUNCH_REGIONS) == 27 + 4


@pytest.mark.parametrize("country", [None, "", "BR", "USA"])
def test_an_unlisted_country_is_closed(country):
    assert launch_region(country) is None
