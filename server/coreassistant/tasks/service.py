"""Tasks, projects, intents (docs/ARCHITECTURE.md D.7).

Reminders are one-shot schedules (kind "reminder") in the durable scheduler, so they
survive restarts. Intents are tasks noticed in conversation that the user has not
asked for explicitly — they wait in the inbox until accepted, dismissed or snoozed.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select

from coreassistant.db.models import Intent, Project, Schedule, Task

OPEN = ("planned", "in_progress", "waiting")
STATUSES = OPEN + ("done", "cancelled")
_W = re.compile(r"[a-zа-яё0-9]+")


def now() -> datetime:
    return datetime.now(UTC)


def aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def utc(dt: datetime | None) -> datetime | None:
    """Store instants in UTC: SQLite drops tzinfo without converting."""
    return None if dt is None else aware(dt).astimezone(UTC)


def similar(a: str, b: str) -> float:
    wa = {w[:5] for w in _W.findall(a.lower()) if len(w) > 2}
    wb = {w[:5] for w in _W.findall(b.lower()) if len(w) > 2}
    return len(wa & wb) / max(len(wa | wb), 1)


class TaskService:
    def __init__(self, sessions, *, tz, notifier=None):
        self.sessions = sessions
        self.tz = tz  # callable -> timezone name
        self.notifier = notifier

    # ---------- projects ----------

    async def project_id(self, name: str | None) -> uuid.UUID | None:
        name = (name or "").strip()
        if not name:
            return None
        async with self.sessions.begin() as s:
            p = await s.scalar(select(Project).where(func.lower(Project.name) == name.lower()))
            if p is None:
                p = Project(name=name)
                s.add(p)
                await s.flush()
            return p.id

    async def projects(self) -> list[dict]:
        async with self.sessions() as s:
            rows = (await s.execute(select(Project).order_by(Project.name))).scalars().all()
            counts = dict((await s.execute(select(Task.project_id, func.count(Task.id)).where(
                Task.status.in_(OPEN)).group_by(Task.project_id))).all())
        return [{"id": str(p.id), "name": p.name, "status": p.status,
                 "description": p.description, "open_tasks": counts.get(p.id, 0)} for p in rows]

    # ---------- tasks ----------

    async def create(self, title: str, *, notes: str = "", due_at: datetime | None = None,
                     remind_at: datetime | None = None, project: str | None = None,
                     priority: int = 2, origin: str = "user",
                     chat_id: uuid.UUID | None = None) -> Task:
        pid = await self.project_id(project)
        t = Task(title=title.strip()[:300], notes=notes, project_id=pid, priority=priority,
                 due_at=utc(due_at), remind_at=utc(remind_at), origin=origin,
                 source_chat_id=chat_id,
                 status="planned")
        async with self.sessions.begin() as s:
            s.add(t)
        await self._sync_reminder(t)
        return t

    async def update(self, task_id: uuid.UUID, **fields) -> Task:
        allowed = {"title", "notes", "due_at", "remind_at", "status", "priority", "project"}
        if bad := set(fields) - allowed:
            raise ValueError(f"cannot update: {bad}")
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"unknown status: {fields['status']}")
        for k in ("due_at", "remind_at"):
            if k in fields:
                fields[k] = utc(fields[k])
        if "project" in fields:
            fields["project_id"] = await self.project_id(fields.pop("project"))
        async with self.sessions.begin() as s:
            t = await s.get(Task, task_id)
            if t is None:
                raise LookupError("task not found")
            for k, v in fields.items():
                setattr(t, k, v)
            if fields.get("status") == "done":
                t.done_at = now()
            elif "status" in fields:
                t.done_at = None
            if "remind_at" in fields:
                t.reminded_at = None
            t.updated_at = now()
        await self._sync_reminder(t)
        return t

    async def _sync_reminder(self, t: Task) -> None:
        async with self.sessions.begin() as s:
            await s.execute(delete(Schedule).where(Schedule.kind == "reminder",
                                                   Schedule.target_id == str(t.id)))
            remind = aware(t.remind_at)
            if remind and t.status in OPEN and remind > now() - timedelta(minutes=1):
                s.add(Schedule(kind="reminder", target_id=str(t.id),
                               spec={"type": "once", "at": remind.isoformat()},
                               next_run_at=remind, enabled=True))

    async def get(self, task_id: uuid.UUID) -> Task | None:
        async with self.sessions() as s:
            return await s.get(Task, task_id)

    async def list_items(self, *, status: str = "open", project_id: uuid.UUID | None = None,
                   due_before: datetime | None = None, limit: int = 200) -> list[Task]:
        async with self.sessions() as s:
            q = select(Task)
            if status == "open":
                q = q.where(Task.status.in_(OPEN))
            elif status != "all":
                q = q.where(Task.status == status)
            if project_id:
                q = q.where(Task.project_id == project_id)
            if due_before:
                q = q.where(Task.due_at.is_not(None), Task.due_at <= due_before)
            q = q.order_by(Task.due_at.is_(None), Task.due_at, Task.priority,
                           Task.created_at.desc()).limit(limit)
            return list((await s.execute(q)).scalars())

    async def fire_reminder(self, task_id: str) -> dict:
        t = await self.get(uuid.UUID(task_id))
        if t is None or t.status not in OPEN:
            return {"skipped": "task closed or missing"}
        due = ""
        if t.due_at:
            due = f"Срок: {aware(t.due_at).astimezone(ZoneInfo(self.tz())):%d.%m %H:%M}"
        if self.notifier:
            await self.notifier.send("reminder", f"Напоминание: {t.title}",
                                     "\n".join(x for x in (due, t.notes) if x), link="#tasks",
                                     data={"task_id": str(t.id)})
        async with self.sessions.begin() as s:
            (await s.get(Task, t.id)).reminded_at = now()
        return {"notified": True}

    async def find_similar_open(self, title: str, threshold: float = 0.6) -> Task | None:
        for t in await self.list_items(status="open"):
            if similar(t.title, title) >= threshold:
                return t
        return None

    # ---------- intents ----------

    async def add_intent(self, **fields) -> Intent:
        if "due_at" in fields:
            fields["due_at"] = utc(fields["due_at"])
        it = Intent(status="suggested", **fields)
        async with self.sessions.begin() as s:
            s.add(it)
        return it

    async def intents(self, status: str = "suggested") -> list[Intent]:
        async with self.sessions() as s:
            q = select(Intent)
            if status == "suggested":  # snoozed ones come back when their time is up
                q = q.where(or_(Intent.status == "suggested",
                                (Intent.status == "snoozed") & (Intent.snooze_until <= now())))
            elif status != "all":
                q = q.where(Intent.status == status)
            return list((await s.execute(q.order_by(Intent.created_at.desc()))).scalars())

    async def similar_intent(self, title: str, threshold: float = 0.6) -> Intent | None:
        for it in await self.intents("suggested"):
            if similar(it.title, title) >= threshold:
                return it
        return None

    async def decide_intent(self, intent_id: uuid.UUID, action: str, *,
                            due_at: datetime | None = None, remind_at: datetime | None = None,
                            title: str | None = None, snooze_days: int = 7) -> Intent:
        async with self.sessions() as s:
            it = await s.get(Intent, intent_id)
        if it is None:
            raise LookupError("intent not found")
        values: dict = {}
        if action == "accept":
            task = await self.create(title or it.title, due_at=due_at or it.due_at,
                                     remind_at=remind_at, project=it.project or None,
                                     origin="intent", chat_id=it.source_chat_id)
            values = {"status": "accepted", "task_id": task.id}
        elif action == "dismiss":
            values = {"status": "dismissed"}
        elif action == "snooze":
            values = {"status": "snoozed", "snooze_until": now() + timedelta(days=snooze_days)}
        else:
            raise ValueError(f"unknown action: {action}")
        async with self.sessions.begin() as s:
            it = await s.get(Intent, intent_id)
            for k, v in values.items():
                setattr(it, k, v)
        return it

    async def counts(self) -> dict:
        start = datetime.now(ZoneInfo(self.tz())).replace(hour=0, minute=0, second=0,
                                                          microsecond=0)
        end = start + timedelta(days=1)
        async with self.sessions() as s:
            open_n = await s.scalar(select(func.count(Task.id)).where(Task.status.in_(OPEN)))
            overdue = await s.scalar(select(func.count(Task.id)).where(
                Task.status.in_(OPEN), Task.due_at.is_not(None), Task.due_at < now()))
            today = await s.scalar(select(func.count(Task.id)).where(
                Task.status.in_(OPEN), Task.due_at >= start, Task.due_at < end))
        return {"open": open_n or 0, "overdue": overdue or 0, "today": today or 0,
                "suggested": len(await self.intents("suggested"))}
