"""Stub route for the India compliance settings (OTT platform registration, grievance officer,
tier).
Not mounted in main.py, so no client can reach it. It stores nothing and always returns the id test.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/india", tags=["india"])


# Pretends to save the India settings and echoes them back. Nothing is stored yet.
@router.post("", status_code=201)
async def create_india(body: dict) -> dict:
    return {
        "id": "test",
        "grievance_officer": body.get("grievance_officer"),
        "tier": body.get("tier", "tier1"),
        "ott_compliance": True,
    }
