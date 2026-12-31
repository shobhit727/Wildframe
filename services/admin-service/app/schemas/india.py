"""Request body shape (Pydantic model) for the India compliance stub route. Changing a field changes
the API input.
"""

from pydantic import BaseModel


# The India settings sent in a request: registration flag, grievance officer name (required) and
# tier.
class IndiaCreate(BaseModel):
    ott_registered: bool = True
    grievance_officer: str
    tier: str = "tier1"
