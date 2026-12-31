"""Request body shape (Pydantic model) for the data processor stub route. Changing a field changes
the API input.
"""

from pydantic import BaseModel


class ProcessorCreate(BaseModel):
    name: str
    dpa_url: str | None = None
    vendor_change_status: str = "pending"
