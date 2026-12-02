import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from coreassistant.api.deps import AuthDevice, State
from coreassistant.db.models import Run, RunStep

router = APIRouter(prefix="/api/v1", tags=["runs"])


class StepOut(BaseModel):
    idx: int
    kind: str
    status: str
    data: dict
    started_at: datetime
    finished_at: datetime | None


class RunOut(BaseModel):
    id: uuid.UUID
    chat_id: uuid.UUID | None
    principal: str
    status: str
    tainted: bool
    usage: dict
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    steps: list[StepOut] = []


@router.get("/runs/{run_id}", response_model=RunOut)
async def get_run(run_id: uuid.UUID, state: State, _: AuthDevice):
    async with state.sessions() as s:
        run = await s.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "run not found")
        steps = (await s.execute(select(RunStep).where(RunStep.run_id == run_id)
                                 .order_by(RunStep.idx))).scalars().all()
    out = RunOut.model_validate(run, from_attributes=True)
    out.steps = [StepOut.model_validate(x, from_attributes=True) for x in steps]
    return out


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, state: State, _: AuthDevice):
    return {"cancelled": await state.manager.cancel(run_id)}


@router.get("/runs/{run_id}/events")
async def run_events(run_id: uuid.UUID, state: State, _: AuthDevice,
                     after_seq: int = Query(0, ge=0)):
    return await state.store.events_after(after_seq, run_id=run_id)


@router.get("/usage")
async def usage(state: State, _: AuthDevice, days: int = Query(1, ge=1, le=366)):
    return await state.spend.summary(days)
