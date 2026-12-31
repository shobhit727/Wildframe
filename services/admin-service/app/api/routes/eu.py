"""Stub route for the EU compliance switches (AVMS, DSA, DMA). Not mounted in main.py, so no client
can reach it.
It stores nothing and always returns the id test. Connect it to the database before mounting it.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/eu", tags=["eu"])


# Pretends to save the EU switches and echoes them back. Nothing is stored yet.
@router.post("", status_code=201)
async def create_eu(body: dict) -> dict:
    return {
        "id": "test",
        "avms": body.get("avms_enabled"),
        "dsa": body.get("dsa_enabled"),
        "compliance": "AVMS+DSA+DMA",
    }
