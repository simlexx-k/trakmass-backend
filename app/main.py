from datetime import datetime
from typing import Dict, Optional

from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, Field

app = FastAPI(
    title="TrakMass Sync API",
    description="Lightweight sync endpoint that mirrors local mutations for TrakMass entries.",
    version="0.1.0",
)


class MassEntryPayload(BaseModel):
    id: str
    profileId: str
    mass: float
    unit: str
    note: Optional[str]
    tags: Optional[list[str]]
    loggedAt: str
    status: str
    createdAt: str
    updatedAt: str


class MassEntryUpdate(BaseModel):
    mass: Optional[float]
    unit: Optional[str]
    note: Optional[str]
    tags: Optional[list[str]]
    loggedAt: Optional[str]
    status: Optional[str]
    updatedAt: Optional[str]


class SyncResponse(BaseModel):
    status: str
    id: Optional[str] = None
    message: Optional[str] = None


store: Dict[str, MassEntryPayload] = {}


@app.get("/", include_in_schema=False)
async def index():
    return {"status": "ready", "entries": len(store)}


@app.post("/v1/mass", response_model=SyncResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_entry(payload: MassEntryPayload):
    if payload.id in store:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Entry {payload.id} already exists",
        )
    store[payload.id] = payload
    return SyncResponse(status="queued", id=payload.id)


@app.patch("/v1/mass/{entry_id}", response_model=SyncResponse)
async def update_entry(
    entry_id: str = Path(..., description="ID of the mass entry to update"),
    payload: MassEntryUpdate = Field(...),
):
    existing = store.get(entry_id)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    updated = existing.copy(update=payload.dict(exclude_unset=True))
    store[entry_id] = updated
    return SyncResponse(status="updated", id=entry_id)


@app.delete("/v1/mass/{entry_id}", response_model=SyncResponse)
async def delete_entry(entry_id: str = Path(..., description="ID of the mass entry to delete")):
    if entry_id not in store:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    del store[entry_id]
    return SyncResponse(status="deleted", id=entry_id)
