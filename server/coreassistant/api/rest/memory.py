"""Memory API: the user's own memory — any authenticated device may view and edit it."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.api.state import memory_maintenance_once
from coreassistant.memory.store import KINDS

router = APIRouter(prefix="/api/v1/memory", tags=["memory"])
Kind = Literal["profile", "preference", "behavior", "fact", "project_note", "decision",
               "commitment", "context", "episode"]

class ItemOut(BaseModel):
    id: uuid.UUID
    kind: str
    content: str
    subject: str
    attributes: dict
    status: str
    epistemic: str
    confidence: float
    sensitivity: str
    expires_at: datetime | None
    valid_to: datetime | None
    superseded_by: uuid.UUID | None
    access_count: int
    has_vector: bool = False
    created_at: datetime
    updated_at: datetime
    score: float | None = None

def out(it, score=None) -> ItemOut:
    o = ItemOut.model_validate(it, from_attributes=True)
    o.has_vector = it.embedding is not None
    o.score = score
    return o

class ItemIn(BaseModel):
    content: str = Field(min_length=3, max_length=400)
    kind: Kind = "fact"
    sensitivity: Literal["normal", "personal", "sensitive"] = "normal"

class ItemPatch(BaseModel):
    content: str | None = Field(None, min_length=3, max_length=400)
    kind: Kind | None = None
    sensitivity: Literal["normal", "personal", "sensitive"] | None = None
    status: Literal["confirmed", "retracted"] | None = None

@router.get("", response_model=list[ItemOut])
async def list_memory(state: State, _: AuthDevice, q: str | None = None,
                      kind: str | None = None, status: str | None = None,
                      limit: int = Query(100, le=500), offset: int = Query(0, ge=0)):
    store = state.memory.store
    if q:
        statuses = (status,) if status else ("confirmed", "candidate")
        hits = await store.search(q, k=limit, statuses=statuses,
                                  kinds=(kind,) if kind else None)
        return [out(h.item, round(h.score, 5)) for h in hits]
    return [out(it) for it in await store.list_items(kind=kind, status=status, limit=limit,
                                                     offset=offset)]

@router.get("/stats")
async def stats(state: State, _: AuthDevice):
    return {"by_status": await state.memory.store.counts(),
            "embedding_model": state.gateway.embed_model,
            "enabled": state.config.current.memory_enabled,
            "extract_delay_s": state.config.current.memory_extract_delay_s,
            "pending_chats": len(await state.memory.extractor.pending_chats()),
            "last_reports": [r.__dict__ for r in state.memory.scheduler.last_reports[:5]]}

@router.get("/{item_id}")
async def get_item(item_id: uuid.UUID, state: State, _: AuthDevice):
    got = await state.memory.store.get(item_id)
    if got is None:
        raise HTTPException(404, "memory not found")
    item, sources, history = got
    return {"item": out(item),
            "sources": [{"type": s.source_type, "ref": s.source_ref, "quote": s.quote,
                         "at": s.observed_at.isoformat()} for s in sources],
            "history": [{"op": h.op, "actor": h.actor, "reason": h.reason, "before": h.before,
                         "after": h.after, "at": h.created_at.isoformat()} for h in history]}

@router.post("", response_model=ItemOut, status_code=201)
async def add_item(body: ItemIn, state: State, device: AuthDevice):
    it = await state.memory.store.add(
        kind=body.kind, content=body.content, status="confirmed", epistemic="user_confirmed",
        sensitivity=body.sensitivity, source=("manual", actor(device), ""), actor=actor(device),
        reason="добавлено вручную")
    await state.audit.write(actor(device), "memory", target=str(it.id), status="added",
                            details={"kind": it.kind})
    return out(it)

@router.patch("/{item_id}", response_model=ItemOut)
async def patch_item(item_id: uuid.UUID, body: ItemPatch, state: State, device: AuthDevice):
    fields = body.model_dump(exclude_none=True)
    if not fields:
        raise HTTPException(422, "нечего менять")
    op = {"confirmed": "confirm", "retracted": "retract"}.get(fields.get("status"), "update")
    if fields.get("status") == "confirmed":
        fields["epistemic"] = "user_confirmed"
        fields["confidence"] = 1.0
    try:
        it = await state.memory.store.update(item_id, actor=actor(device), op=op,
                                             reason="изменено пользователем", **fields)
    except LookupError:
        raise HTTPException(404, "memory not found") from None
    await state.audit.write(actor(device), "memory", target=str(item_id), status=op,
                            details={"fields": sorted(fields)})
    return out(it)

@router.delete("/{item_id}", status_code=204)
async def delete_item(item_id: uuid.UUID, state: State, device: AuthDevice,
                      hard: bool = False):
    store = state.memory.store
    if hard:
        if not await store.hard_delete(item_id, actor=actor(device)):
            raise HTTPException(404, "memory not found")
    else:
        try:
            await store.update(item_id, actor=actor(device), op="retract", status="retracted",
                               reason="отозвано пользователем")
        except LookupError:
            raise HTTPException(404, "memory not found") from None
    await state.audit.write(actor(device), "memory", target=str(item_id),
                            status="hard_deleted" if hard else "retracted")

class ExtractIn(BaseModel):
    chat_id: uuid.UUID | None = None

@router.post("/extract")
async def extract_now(body: ExtractIn, state: State, _: AuthDevice):
    sched = state.memory.scheduler
    reports = [await sched.run(body.chat_id)] if body.chat_id else await sched.run_pending()
    return [r.__dict__ for r in reports]

@router.post("/maintenance")
async def maintenance(state: State, _: AdminDevice):
    return await memory_maintenance_once(state)

KIND_NAMES = {k: k for k in KINDS}
