"""Request schema for the accessibility settings of one title (captions, audio description, keyboard
navigation)."""

from pydantic import BaseModel
from uuid import UUID


# Request body that sets the accessibility options of one title.
class AccessibilityCreate(BaseModel):
    content_id: UUID
    captions_enabled: bool = True
    audio_description: bool = False
    keyboard_nav: bool = True
