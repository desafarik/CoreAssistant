"""Tasks, projects, intents (client) · automations, notifications, Telegram, jobs (admin)."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.scheduler.schedules import ScheduleError
from coreassistant.tasks.service import aware

router = APIRouter(prefix="/api/v1", tags=["tasks"])


def iso(dt: datetime | None) -> str | None:
    return aware(dt).isoformat() if dt else None


def task_out(t, projects: dict | None = None) -> dict:
    return {"id": str(t.id), "title": t.title, "notes": t.notes, "status": t.status,
            "priority": t.priority, "due_at": iso(t.due_at), "remind_at": iso(t.remind_at),
            "reminded_at": iso(t.reminded_at), "origin": t.origin,
            "project_id": str(t.project_id) if t.project_id else None,
            "project": (projects or {}).get(t.project_id),
            "source_chat_id": str(t.source_chat_id) if t.source_chat_id else None,
            "created_at": iso(t.created_at), "done_at": iso(t.done_at)}


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    notes: str = ""
    due_at: datetime | None = None
    remind_at: datetime | None = None
    project: str | None = None
    priority: int = Field(2, ge=1, le=3)


class TaskPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    notes: str | None = None
    due_at: datetime | None = None
    remind_at: datetime | None = None
    clear_due: bool = False
    clear_remind: bool = False
    project: str | None = None
    priority: int | None = Field(None, ge=1, le=3)
    status: Literal["planned", "in_progress", "waiting", "done", "cancelled"] | None = None


async def _projects(state) -> dict:
    return {uuid.UUID(p["id"]): p["name"] for p in await state.tasks.projects()}


@router.get("/tasks")
async def list_tasks(state: State, _: AuthDevice, status: str = "open",
                     project_id: uuid.UUID | None = None):
    projects = await _projects(state)
    return [task_out(t, projects) for t in
            await state.tasks.list_items(status=status, project_id=project_id)]


@router.get("/tasks/summary")
async def tasks_summary(state: State, _: AuthDevice):
    return {**await state.tasks.counts(), "projects": await state.tasks.projects()}


@router.post("/tasks", status_code=201)
async def create_task(body: TaskIn, state: State, device: AuthDevice):
    t = await state.tasks.create(body.title, notes=body.notes, due_at=body.due_at,
                                 remind_at=body.remind_at, project=body.project,
                                 priority=body.priority, origin="user")
    await state.audit.write(actor(device), "task", target=str(t.id), status="created")
    return task_out(t, await _projects(state))


@router.patch("/tasks/{task_id}")
async def patch_task(task_id: uuid.UUID, body: TaskPatch, state: State, device: AuthDevice):
    fields = body.model_dump(exclude_none=True, exclude={"clear_due", "clear_remind"})
    if body.clear_due:
        fields["due_at"] = None
    if body.clear_remind:
        fields["remind_at"] = None
    try:
        t = await state.tasks.update(task_id, **fields)
    except LookupError:
        raise HTTPException(404, "task not found") from None
    await state.audit.write(actor(device), "task", target=str(task_id),
                            status=fields.get("status", "updated"))
    return task_out(t, await _projects(state))


# ---------- intents ----------

def intent_out(i) -> dict:
    return {"id": str(i.id), "kind": i.kind, "title": i.title, "quote": i.quote,
            "confidence": i.confidence, "due_hint": i.due_hint, "due_at": iso(i.due_at),
            "project": i.project, "status": i.status, "snooze_until": iso(i.snooze_until),
            "source_chat_id": str(i.source_chat_id) if i.source_chat_id else None,
            "task_id": str(i.task_id) if i.task_id else None, "created_at": iso(i.created_at)}


class IntentDecision(BaseModel):
    action: Literal["accept", "dismiss", "snooze"]
    title: str | None = None
    due_at: datetime | None = None
    remind_at: datetime | None = None
    snooze_days: int = Field(7, ge=1, le=365)


@router.get("/intents")
async def list_intents(state: State, _: AuthDevice, status: str = "suggested"):
    return [intent_out(i) for i in await state.tasks.intents(status)]


@router.post("/intents/{intent_id}")
async def decide_intent(intent_id: uuid.UUID, body: IntentDecision, state: State,
                        device: AuthDevice):
    try:
        it = await state.tasks.decide_intent(intent_id, body.action, title=body.title,
                                             due_at=body.due_at, remind_at=body.remind_at,
                                             snooze_days=body.snooze_days)
    except LookupError:
        raise HTTPException(404, "intent not found") from None
    await state.audit.write(actor(device), "intent", target=str(intent_id), status=it.status)
    return intent_out(it)


# ---------- notifications ----------

@router.get("/notifications")
async def notifications(state: State, _: AuthDevice, limit: int = Query(50, le=200),
                        unread_only: bool = False):
    items = await state.notifier.list_items(limit, unread_only)
    return {"unread": await state.notifier.unread(),
            "items": [{"id": str(n.id), "kind": n.kind, "title": n.title, "body": n.body,
                       "link": n.link, "data": n.data, "channels": n.channels,
                       "created_at": iso(n.created_at), "read_at": iso(n.read_at)}
                      for n in items]}


class ReadIn(BaseModel):
    ids: list[uuid.UUID] | None = None  # None = all


@router.post("/notifications/read")
async def read_notifications(body: ReadIn, state: State, _: AuthDevice):
    await state.notifier.mark_read(body.ids)
    return {"unread": await state.notifier.unread()}


# ---------- automations (admin) ----------

class AutomationIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    instruction: str = Field(min_length=5, max_length=4000)
    schedule: dict
    notify: Literal["always", "on_change", "never"] = "always"


class AutomationPatch(BaseModel):
    title: str | None = None
    instruction: str | None = None
    schedule: dict | None = None
    notify: Literal["always", "on_change", "never"] | None = None
    enabled: bool | None = None


@router.get("/admin/automations")
async def list_automations(state: State, _: AdminDevice):
    return await state.automations.list_items()


@router.post("/admin/automations", status_code=201)
async def create_automation(body: AutomationIn, state: State, admin: AdminDevice):
    try:
        a = await state.automations.create(body.title, body.instruction, body.schedule,
                                           body.notify)
    except (ScheduleError, ValueError) as e:
        raise HTTPException(422, str(e)) from None
    await state.audit.write(actor(admin), "automation", target=a.title, status="created",
                            details={"schedule": a.schedule})
    return next(x for x in await state.automations.list_items() if x["id"] == str(a.id))


@router.patch("/admin/automations/{automation_id}")
async def patch_automation(automation_id: uuid.UUID, body: AutomationPatch, state: State,
                           admin: AdminDevice):
    try:
        a = await state.automations.update(automation_id, **body.model_dump(exclude_none=True))
    except LookupError:
        raise HTTPException(404, "automation not found") from None
    except (ScheduleError, ValueError) as e:
        raise HTTPException(422, str(e)) from None
    await state.audit.write(actor(admin), "automation", target=a.title, status="updated")
    return next(x for x in await state.automations.list_items() if x["id"] == str(a.id))


@router.delete("/admin/automations/{automation_id}", status_code=204)
async def delete_automation(automation_id: uuid.UUID, state: State, admin: AdminDevice):
    if not await state.automations.delete(automation_id):
        raise HTTPException(404, "automation not found")
    await state.audit.write(actor(admin), "automation", target=str(automation_id),
                            status="deleted")


@router.post("/admin/automations/{automation_id}/run")
async def run_automation(automation_id: uuid.UUID, state: State, _: AdminDevice):
    job = await state.jobs.enqueue("automation", {"target_id": str(automation_id)},
                                   dedupe_key=f"automation:{automation_id}")
    state.worker.wake()
    return {"job_id": job}


@router.post("/admin/digest/send")
async def send_digest(state: State, _: AdminDevice):
    return await state.digest.send()


@router.get("/admin/jobs")
async def list_jobs(state: State, _: AdminDevice, status: str | None = None,
                    limit: int = Query(50, le=200)):
    return [{"id": j.id, "kind": j.kind, "payload": j.payload, "status": j.status,
             "attempts": j.attempts, "max_attempts": j.max_attempts,
             "run_after": iso(j.run_after), "error": j.error, "result": j.result,
             "created_at": iso(j.created_at), "finished_at": iso(j.finished_at)}
            for j in await state.jobs.list(limit, status)]


# ---------- Telegram (admin) ----------

class TelegramToken(BaseModel):
    token: str = Field(min_length=20, max_length=200)


@router.get("/admin/telegram")
async def telegram_status(state: State, _: AdminDevice):
    return state.telegram.status()


@router.put("/admin/telegram/token")
async def telegram_token(body: TelegramToken, state: State, admin: AdminDevice):
    try:
        st = await state.telegram.set_token(body.token.strip())
    except Exception as e:  # noqa: BLE001 — wrong token, network
        raise HTTPException(422, f"Telegram не принял токен: {e}") from None
    await state.audit.write(actor(admin), "secret", target="telegram_bot_token", status="set")
    return st


@router.delete("/admin/telegram/token")
async def telegram_token_delete(state: State, admin: AdminDevice):
    st = await state.telegram.set_token(None)
    await state.audit.write(actor(admin), "secret", target="telegram_bot_token",
                            status="deleted")
    return st


@router.post("/admin/telegram/link-code")
async def telegram_code(state: State, _: AdminDevice):
    if not state.telegram.token:
        raise HTTPException(409, "сначала задайте токен бота")
    return {"code": state.telegram.new_code(), "bot": state.telegram.bot_info.get("username"),
            "expires_in_s": 900}


@router.delete("/admin/telegram/link")
async def telegram_unlink(state: State, admin: AdminDevice):
    await state.telegram.unlink()
    await state.audit.write(actor(admin), "telegram", status="unlinked")
    return state.telegram.status()


@router.post("/admin/telegram/test")
async def telegram_test(state: State, _: AdminDevice):
    n = await state.notifier.send("test", "Проверка уведомлений",
                                  "Если вы это видите — канал работает.")
    return {"channels": n.channels}
