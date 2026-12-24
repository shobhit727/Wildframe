"""The personal data search-service holds, and what account deletion does to it."""

from wildframe_compliance.erasure import Delete, Expire, PrivacyMap

from app.models import SearchQuery

PRIVACY = PrivacyMap(
    service="search-service",
    # The search index holds catalog entries only, so nothing to remove there.
    rules=(Delete(SearchQuery),),
    expiries=(Expire(SearchQuery, "created_at", "SEARCH_QUERY_RETENTION_DAYS", 90),),
)
