"""DRM schemas: the request shape used to set the DRM settings of a title."""

from uuid import UUID

from pydantic import BaseModel


# Request body that sets the DRM settings of one title: which systems are on, device limit, licence
# hours, offline.
class DRMCreate(BaseModel):
    content_id: UUID
    fairplay_enabled: bool = True
    widevine_enabled: bool = True
    device_limit: int = 3
    expiry_hours: int = 48
    offline_allowed: bool = False
