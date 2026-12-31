"""Time helper: gives the current UTC time without a timezone, as the database columns expect."""

from datetime import UTC, datetime


def naive_utc_now() -> datetime:
    """Return UTC now as naive datetime for TIMESTAMP WITHOUT TIME ZONE columns."""
    return datetime.now(UTC).replace(tzinfo=None)
