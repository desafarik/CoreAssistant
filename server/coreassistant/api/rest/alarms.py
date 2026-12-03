"""Phone alarms.

``GET /api/v1/alarms`` — all alarms with ``next_at``.
``POST /api/v1/alarms`` — create; ``PATCH /{id}`` — edit; ``DELETE /{id}``.
``POST /{id}/skip`` — skip the next ring (repeating) or turn off (one-off).
``POST /{id}/fired`` — the phone rang it (a one-off turns off).
Every change emits ``alarms_changed`` on /ws/session.
"""

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from coreassistant.alarms.service import AlarmError
from coreassistant.api.deps import AuthDevice, State

router = APIRouter(prefix="/api/v1/alarms", tags=["alarms"])


class AlarmIn(BaseModel):
    hour: int | None = Field(None, ge=0, le=23)
    minute: int | None = Field(None, ge=0, le=59)
    days: list[int] | None = None
    date: str | None = Field(None, max_length=10)
    label: str | None = Field(None, max_length=100)
    enabled: bool | None = None
    snooze_min: int | None = Field(None, ge=1, le=60)
    vibrate: bool | None = None
    skip_until: str | None = Field(None, max_length=10)


def _fields(body: AlarmIn) -> dict:
    return body.model_dump(exclude_unset=True)


@router.get("")
async def list_alarms(state: State, _: AuthDevice):
    return [state.alarms.out(a) for a in await state.alarms.list()]


@router.post("")
async def create(body: AlarmIn, state: State, _: AuthDevice):
    if body.hour is None or body.minute is None:
        raise HTTPException(422, "hour и minute обязательны")
    try:
        return state.alarms.out(await state.alarms.create(_fields(body), origin="phone"))
    except AlarmError as e:
        raise HTTPException(422, str(e)) from e


@router.patch("/{alarm_id}")
async def edit(alarm_id: uuid.UUID, body: AlarmIn, state: State, _: AuthDevice):
    try:
        return state.alarms.out(await state.alarms.update(alarm_id, _fields(body)))
    except AlarmError as e:
        raise HTTPException(404, str(e)) from e


@router.delete("/{alarm_id}")
async def remove(alarm_id: uuid.UUID, state: State, _: AuthDevice):
    if not await state.alarms.delete(alarm_id):
        raise HTTPException(404, "будильник не найден")
    return {"ok": True}


@router.post("/{alarm_id}/skip")
async def skip(alarm_id: uuid.UUID, state: State, _: AuthDevice):
    try:
        return state.alarms.out(await state.alarms.skip_next(alarm_id))
    except AlarmError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/{alarm_id}/fired")
async def fired(alarm_id: uuid.UUID, state: State, _: AuthDevice):
    await state.alarms.fired(alarm_id)
    return {"ok": True}
