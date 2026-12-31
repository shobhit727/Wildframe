"""Commerce route: a placeholder that answers with a fixed reply and stores nothing.

It is not registered in main.py, so the service does not serve it.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/commerce", tags=["commerce"])


# Placeholder: returns a fixed reply and writes nothing. Register it only once it does real work.
@router.post("", status_code=201)
async def create_commerce(body: dict) -> dict:
    return {
        "id": "test",
        "invoice_id": body.get("invoice_id"),
        "tax_calculated": True,
        "ledger": True,
    }
