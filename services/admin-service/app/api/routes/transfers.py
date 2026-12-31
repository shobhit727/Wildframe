"""Stub route for international data transfers: which legal mechanism is used (default SCC) and
whether an adequacy decision applies.
Not mounted in main.py. It stores nothing; adequacy_check is always True, so no real check is made
yet.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/transfers", tags=["transfers"])


# Pretends to record a transfer and echoes the mechanism back. Nothing is stored and nothing is
# checked.
@router.post("", status_code=201)
async def create_transfer(body: dict) -> dict:
    return {
        "id": "test",
        "mechanism": body.get("mechanism", "SCC"),
        "adequacy_check": True,
    }
