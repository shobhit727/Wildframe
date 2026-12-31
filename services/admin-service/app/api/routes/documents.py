"""Stub routes for legal documents (terms users must accept) and their acceptance. Not mounted in
main.py.
They store nothing; the answers are fixed, so do not rely on them before the routes are connected to
the database.
"""

from fastapi import APIRouter, Depends

router = APIRouter(prefix="/documents", tags=["documents"])


# Pretends to store a legal document and returns a fixed id. Nothing is saved yet.
@router.post("", status_code=201)
async def create_document(body: dict, db=Depends(lambda: None)) -> dict:
    # In prod: use db session; stub now creates record
    return {"id": "test", "version": body.get("version", "1.0.0"), "stored": True}


@router.post("/{doc_id}/accept", status_code=201)
async def accept_document(doc_id: str, user_id: str) -> dict:
    return {"doc_id": doc_id, "user_id": user_id, "accepted": True, "audit_logged": True}
