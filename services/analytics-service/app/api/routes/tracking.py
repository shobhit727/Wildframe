"""Routes for /tracking: where the website reports a visitor's consent choice.

Right now this is a placeholder: it echoes back the consent mode and a fixed retention and stores
nothing. Read it before wiring real tracking storage to the consent flow.

Not connected yet: app/main.py does not include this router, so no request reaches it.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/tracking", tags=["tracking"])


# POST /tracking: placeholder that answers 201 with a fixed id ("test"); nothing is saved yet.
@router.post("", status_code=201)
async def create_tracking(body: dict) -> dict:
    return {
        "id": "test",
        "consent_mode": body.get("consent_mode", "denied"),
        "sdk_governed": True,
        "retention": 365,
    }
