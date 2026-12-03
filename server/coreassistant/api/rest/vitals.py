"""Health data from the phone (Health Connect).

``POST /api/v1/vitals/ingest`` ``{"samples": [...]}`` — idempotent by ``uid``.
``GET /api/v1/vitals/status`` — what is stored and when it last synced.
``GET /api/v1/vitals/summary?days=7`` / ``?date=YYYY-MM-DD`` — summary computed by code.
``DELETE /api/v1/vitals`` — forget everything (admin).
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.vitals.store import summary_text

router = APIRouter(prefix="/api/v1/vitals", tags=["vitals"])


class IngestIn(BaseModel):
    samples: list[dict] = Field(max_length=5000)


@router.post("/ingest")
async def ingest(body: IngestIn, state: State, device: AuthDevice):
    added = await state.vitals.ingest(body.samples, device.id)
    return {"received": len(body.samples), "added": added}


@router.get("/status")
async def status(state: State, _: AuthDevice):
    return await state.vitals.status()


@router.get("/summary")
async def summary(state: State, _: AuthDevice, days: int = 7,
                  date_: str | None = Query(None, alias="date")):
    day = None
    if date_:
        try:
            day = date.fromisoformat(date_)
        except ValueError as e:
            raise HTTPException(422, "date: YYYY-MM-DD") from e
    data = await state.vitals.analyze(days=days, day=day)
    return {"data": data, "text": summary_text(data)}


@router.delete("")
async def forget(state: State, device: AdminDevice):
    n = await state.vitals.forget()
    await state.audit.write(actor(device), "vitals.forget", details={"deleted": n})
    return {"deleted": n}
