"""Stub route for data processors (vendors that handle personal data, with a link to their data
processing agreement).
Not mounted in main.py. It returns a fixed answer and stores nothing yet.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/processors", tags=["processors"])


@router.post("", status_code=201)
async def create_processor(body: dict) -> dict:
    return {"id": "test", "name": body.get("name"), "dpa_stored": True}
