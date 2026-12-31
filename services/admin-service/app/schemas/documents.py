"""Request body shape (Pydantic model) for the legal document stub route. Changing a field changes
the API input.
"""

from pydantic import BaseModel


class DocumentCreate(BaseModel):
    title: str
    version: str
    content: str
    acceptance_required: bool = True
