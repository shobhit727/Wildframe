"""Input schema for the commerce route (not registered in main.py)."""

from pydantic import BaseModel


class CommerceCreate(BaseModel):
    invoice_id: str
    amount_cents: int
    tax_cents: int
    currency: str = "USD"
