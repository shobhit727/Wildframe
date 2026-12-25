"""Ages, counted on the server from the UTC date.

A birthday on 29 February counts from 1 March in other years. A teen profile
stores only the month of birth, so the birthday month counts as not yet passed:
the answer is never older than the person is.
"""

from datetime import UTC, date, datetime

ADULT_AGE = 18
MAX_PLAUSIBLE_AGE = 120


def today_utc() -> date:
    return datetime.now(UTC).date()


def age_on(born: date, today: date | None = None) -> int:
    today = today or today_utc()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def age_from_month(year: int, month: int, today: date | None = None) -> int:
    today = today or today_utc()
    return today.year - year - (today.month <= month)
