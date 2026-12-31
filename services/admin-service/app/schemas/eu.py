"""Request body shape (Pydantic model) for the EU compliance stub route. Changing a field changes
the API input.
"""

from pydantic import BaseModel


# The EU switches sent in a request: AVMS and DSA on by default, DMA off by default.
class EUCreate(BaseModel):
    avms_enabled: bool = True
    dsa_enabled: bool = True
    dma_enabled: bool = False
