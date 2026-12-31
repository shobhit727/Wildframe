"""Request shape for the consent endpoint: which user, and their cookie and consent choices."""

from pydantic import BaseModel
from uuid import UUID


# Request body for POST /tracking; the defaults are the most private choices.
class TrackingCreate(BaseModel):
    user_id: UUID
    cookie_consent: str = "essential"
    sdk_governed: bool = True
    consent_mode: str = "denied"
