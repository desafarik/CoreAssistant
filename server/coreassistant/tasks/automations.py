"""Automations (agent runs on a schedule) and the daily digest."""

import asyncio
import contextlib
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select

from coreassistant.db.models import (
    Approval,
    Automation,
    Chat,
    Intent,
    MemoryItem,
    Message,
    Run,
    Schedule,
)
from coreassistant.scheduler.schedules import describe, next_run, validate
from coreassistant.tasks.service import TaskService, aware


def now() -> datetime:
    return datetime.now(UTC)


class AutomationService:
    def __init__(self, sessions, *, tz, notifier=None):
        self.sessions = sessions
        self.tz = tz
        self.notifier = notifier
        self.manager = None  # set by the composition root (RunManager)

    async def _sync_schedule(self, a: Automation) -> None:
        async with self.sessions.begin() as s:
            await s.execute(delete(Schedule).where(Schedule.kind == "automation",
                                                   Schedule.target_id == str(a.id)))
            if a.enabled:
                s.add(Schedule(kind="automation", target_id=str(a.id), spec=a.schedule,
                               next_run_at=next_run(a.schedule, now(), self.tz()), enabled=True))

    async def create(self, title: str, instruction: str, schedule: dict,
                     notify: str = "always") -> Automation:
        validate(schedule, self.tz())
        if notify not in ("always", "on_change", "never"):
            raise ValueError("notify: always | on_change | never")
        a = Automation(title=title.strip()[:200], instruction=instruction.strip(),
                       schedule=schedule, notify=notify, enabled=True)
        async with self.sessions.begin() as s:
            s.add(a)
        await self._sync_schedule(a)
        return a

    async def update(self, automation_id: uuid.UUID, **fields) -> Automation:
        allowed = {"title", "instruction", "schedule", "notify", "enabled"}
        if bad := set(fields) - allowed:
            raise ValueError(f"cannot update: {bad}")
        if "schedule" in fields:
            validate(fields["schedule"], self.tz())
        async with self.sessions.begin() as s:
            a = await s.get(Automation, automation_id)
            if a is None:
                raise LookupError("automation not found")
            for k, v in fields.items():
                setattr(a, k, v)
            a.updated_at = now()
        await self._sync_schedule(a)
        return a

    async def delete(self, automation_id: uuid.UUID) -> bool:
        async with self.sessions.begin() as s:
            a = await s.get(Automation, automation_id)
            if a is None:
                return False
            await s.delete(a)
            await s.execute(delete(Schedule).where(Schedule.target_id == str(automation_id)))
        return True

    async def list_items(self) -> list[dict]:
        async with self.sessions() as s:
            rows = (await s.execute(select(Automation).order_by(Automation.created_at))).scalars()
            scheds = {x.target_id: x for x in (await s.execute(select(Schedule).where(
                Schedule.kind == "automation"))).scalars()}
            items = list(rows)
        out = []
        for a in items:
            sch = scheds.get(str(a.id))
            out.append({"id": str(a.id), "title": a.title, "instruction": a.instruction,
                        "schedule": a.schedule, "schedule_text": describe(a.schedule, self.tz()),
                        "notify": a.notify, "enabled": a.enabled,
                        "chat_id": str(a.chat_id) if a.chat_id else None,
                        "next_run_at": aware(sch.next_run_at).isoformat()
                        if sch and sch.next_run_at else None,
                        "last_run_at": aware(a.last_run_at).isoformat() if a.last_run_at else None,
                        "last_status": a.last_status})
        return out

    async def run(self, automation_id: str) -> dict:
        """Job handler: one execution of the automation as an agent run."""
        async with self.sessions.begin() as s:
            a = await s.get(Automation, uuid.UUID(automation_id))
            if a is None or not a.enabled:
                return {"skipped": "disabled or deleted"}
            if a.chat_id is None or await s.get(Chat, a.chat_id) is None:
                chat = Chat(title=f"Автоматизация: {a.title}", kind="automation")
                s.add(chat)
                await s.flush()
                a.chat_id = chat.id
            chat_id, title, notify = a.chat_id, a.title, a.notify
            instruction, last_hash = a.instruction, a.last_result_hash
        acc = await self.manager.submit(chat_id, instruction, None,
                                        principal=f"automation:{automation_id}")
        task = self.manager.tasks.get(acc.run_id)
        if task:
            with contextlib.suppress(BaseException):
                await asyncio.shield(task)
        async with self.sessions() as s:
            run = await s.get(Run, acc.run_id)
            text = await s.scalar(select(Message.content).where(
                Message.run_id == acc.run_id, Message.role == "assistant")) or ""
        status = run.status if run else "failed"
        digest = hashlib.sha256(text.strip().encode()).hexdigest()
        changed = digest != last_hash
        if self.notifier and status == "succeeded" and (
                notify == "always" or (notify == "on_change" and changed)):
            await self.notifier.send("automation", title, text[:3500],
                                     link=f"#chat/{chat_id}",
                                     data={"automation_id": automation_id,
                                           "run_id": str(acc.run_id)})
        elif self.notifier and status != "succeeded":
            await self.notifier.send("automation", f"Автоматизация не выполнена: {title}",
                                     (run.error if run else "") or status,
                                     link=f"#chat/{chat_id}",
                                     data={"automation_id": automation_id,
                                           "run_id": str(acc.run_id)})
        async with self.sessions.begin() as s:
            a = await s.get(Automation, uuid.UUID(automation_id))
            if a:
                a.last_run_at, a.last_status = now(), status
                if status == "succeeded":
                    a.last_result_hash = digest
        return {"run_id": str(acc.run_id), "status": status, "changed": changed}


class DigestService:
    def __init__(self, sessions, tasks: TaskService, *, tz, notifier):
        self.sessions = sessions
        self.tasks = tasks
        self.tz = tz
        self.notifier = notifier
        self.calendar = None  # integrations.google.Calendar, set by the composition root
        self.gmail = None  # integrations.gmail.Gmail

    async def calendar_lines(self) -> list[str]:
        cal = self.calendar
        if cal is None or not cal.account.has("calendar"):
            return []
        try:
            return await cal.today_lines()
        except Exception as e:  # noqa: BLE001 — the digest must go out anyway
            return [f"(календарь недоступен: {str(e)[:120]})"]

    async def mail_lines(self) -> list[str]:
        gm = self.gmail
        if gm is None or not gm.account.has("mail"):
            return []
        try:
            total, lines = await gm.digest_lines()
        except Exception as e:  # noqa: BLE001
            return [f"(почта недоступна: {str(e)[:120]})"]
        if not total:
            return []
        more = f" (показаны {len(lines)})" if total > len(lines) else ""
        return [f"Непрочитанные письма за сутки: {total}{more}", *lines]

    async def build(self) -> tuple[str, str]:
        z = ZoneInfo(self.tz())
        today_end = datetime.now(z).replace(hour=23, minute=59, second=59)
        items = await self.tasks.list_items(status="open")
        overdue = [t for t in items if t.due_at and aware(t.due_at) < now()]
        today = [t for t in items if t.due_at and now() <= aware(t.due_at) <= today_end]
        async with self.sessions() as s:
            approvals = await s.scalar(select(func.count(Approval.id))
                                       .where(Approval.status == "pending"))
            memory_inbox = await s.scalar(select(func.count(MemoryItem.id))
                                          .where(MemoryItem.status == "candidate"))
            intents = await s.scalar(select(func.count(Intent.id))
                                     .where(Intent.status == "suggested"))
        lines = []
        events = await self.calendar_lines()
        if events:
            lines.append("В календаре сегодня:")
            lines += events[:15]
        lines += await self.mail_lines()
        if overdue:
            lines.append("Просрочено:")
            lines += [f"• {t.title} (срок {aware(t.due_at).astimezone(z):%d.%m})"
                      for t in overdue[:10]]
        if today:
            lines.append("Сегодня:")
            lines += [f"• {t.title} — {aware(t.due_at).astimezone(z):%H:%M}" for t in today[:10]]
        undated = [t for t in items if not t.due_at]
        if undated:
            lines.append(f"Без срока: {len(undated)}")
        extra = [f"ждут вашего решения: {approvals}" if approvals else "",
                 f"предложенных задач: {intents}" if intents else "",
                 f"записей памяти на проверку: {memory_inbox}" if memory_inbox else ""]
        extra = [x for x in extra if x]
        if extra:
            lines.append("Входящие — " + ", ".join(extra))
        title = f"Дайджест на {datetime.now(z):%d.%m}: задач сегодня {len(today)}" + (
            f", просрочено {len(overdue)}" if overdue else "")
        return title, "\n".join(lines) or "Задач на сегодня нет. Хорошего дня!"

    async def send(self, _payload: dict | None = None) -> dict:
        title, body = await self.build()
        await self.notifier.send("digest", title, body, link="#tasks")
        return {"sent": True}

    async def sync_schedule(self, enabled: bool, time_hm: str) -> None:
        spec = {"type": "daily", "time": time_hm}
        async with self.sessions.begin() as s:
            row = await s.scalar(select(Schedule).where(Schedule.kind == "digest",
                                                        Schedule.target_id == "daily"))
            if not enabled:
                if row:
                    await s.delete(row)
                return
            if row and row.spec == spec and row.enabled:
                return
            if row is None:
                row = Schedule(kind="digest", target_id="daily", spec=spec, enabled=True)
                s.add(row)
            row.spec, row.enabled = spec, True
            row.next_run_at = next_run(spec, now() - timedelta(seconds=1), self.tz())
