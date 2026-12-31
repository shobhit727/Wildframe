"""Request body shape (Pydantic model) for the transfer stub route. Changing a field changes the API
input.
"""

from pydantic import BaseModel


# A data transfer request: source and target region, the legal mechanism (default SCC) and adequacy
# flag.
class TransferCreate(BaseModel):
    source_region: str
    target_region: str
    mechanism: str = "SCC"
    adequacy: bool = False
