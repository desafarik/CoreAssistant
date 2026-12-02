"""Change monitors (admin): list, create, edit, pause, check now, delete."""

import uuid

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor

router = APIRouter(prefix="/api/v1/admin/monitors", tags=["monitors"])


class MonitorIn(BaseModel):
    title: str = Field("", max_length=200)
    kind: str = Field(pattern="^(page|mail)$")
    config: dict = Field(default_factory=dict)
    interval_min: int = Field(60, ge=15, le=10080)


class MonitorPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    config: dict | None = None
    interval_min: int | None = Field(None, ge=15, le=10080)
    enabled: bool | None = None


@router.get("")
async def list_monitors(state: State, _: AdminDevice):
    return await state.monitors.list_items()


@router.post("", status_code=201)
async def create(body: MonitorIn, state: State, admin: AdminDevice):
    try:
        m = await state.monitors.create(body.title, body.kind, body.config, body.interval_min)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await state.audit.write(actor(admin), "monitor", target=m.title, status="created")
    return state.monitors.as_dict(m)


@router.patch("/{monitor_id}")
async def update(monitor_id: uuid.UUID, body: MonitorPatch, state: State, _: AdminDevice):
    fields = body.model_dump(exclude_none=True)
    try:
        m = await state.monitors.update(monitor_id, **fields)
    except LookupError as e:
        raise HTTPException(404, "слежение не найдено") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return state.monitors.as_dict(m)


@router.post("/{monitor_id}/check")
async def check_now(monitor_id: uuid.UUID, state: State, _: AdminDevice):
    if await state.monitors.get(monitor_id) is None:
        raise HTTPException(404, "слежение не найдено")
    result = await state.monitors.check(monitor_id)
    m = await state.monitors.get(monitor_id)
    return {"result": result, "monitor": state.monitors.as_dict(m)}


@router.delete("/{monitor_id}", status_code=204)
async def delete(monitor_id: uuid.UUID, state: State, admin: AdminDevice):
    if not await state.monitors.delete(monitor_id):
        raise HTTPException(404, "слежение не найдено")
    await state.audit.write(actor(admin), "monitor", target=str(monitor_id), status="deleted")
    return Response(status_code=204)
