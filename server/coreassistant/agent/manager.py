"""Run manager: accepts a user message, creates a Run and executes it in the background.

The run lives on the server regardless of the client connection (docs/ARCHITECTURE.md,
D.2.2). Stage 1 executes runs as asyncio tasks inside the api process; the worker
process with a durable queue takes over at stage 4.
"""

import asyncio
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from coreassistant.agent.runtime import AgentRuntime, RunRequest
from coreassistant.agent.store import RunStore
from coreassistant.db.models import Chat, Message, Run, utcnow


@dataclass(slots=True)
class Accepted:
    run_id: uuid.UUID
    message_id: uuid.UUID
    duplicate: bool = False


class ChatNotFound(LookupError):
    pass


class KillSwitchOn(RuntimeError):
    pass


class RunManager:
    def __init__(self, store: RunStore, runtime: AgentRuntime):
        self.store = store
        self.runtime = runtime
        self.tasks: dict[uuid.UUID, asyncio.Task] = {}
        self.on_run_done: list = []  # callbacks(chat_id) — e.g. memory extraction scheduling

    async def recover(self) -> int:
        """Runs left 'queued'/'running' by a previous process cannot continue in stage 1."""
        async with self.store.sessions.begin() as s:
            res = await s.execute(
                update(Run).where(Run.status.in_(("queued", "running")))
                .values(status="failed", error="Прерван перезапуском сервера",
                        finished_at=utcnow()))
        return res.rowcount or 0

    async def submit(self, chat_id: uuid.UUID, text: str, client_msg_id: str | None,
                     principal: str = "secretary") -> Accepted:
        if self.runtime.kill_switch:
            raise KillSwitchOn("Ассистент остановлен стоп-краном")
        sessions = self.store.sessions
        if client_msg_id:
            async with sessions() as s:
                existing = await s.scalar(select(Message)
                                          .where(Message.client_msg_id == client_msg_id))
            if existing:  # idempotent retry from the client
                return Accepted(existing.run_id, existing.id, duplicate=True)

        run_id, msg_id = uuid.uuid4(), uuid.uuid4()
        try:
            async with sessions.begin() as s:
                chat = await s.get(Chat, chat_id)
                if chat is None:
                    raise ChatNotFound(str(chat_id))
                s.add(Run(id=run_id, chat_id=chat_id, principal=principal, status="queued",
                          budget={"max_iterations": self.runtime.budget.max_iterations,
                                  "deadline_s": self.runtime.budget.deadline_s}))
                s.add(Message(id=msg_id, chat_id=chat_id, role="user", content=text,
                              run_id=run_id, client_msg_id=client_msg_id))
                chat.updated_at = utcnow()
                if chat.title == "Новый чат":
                    chat.title = _title_from(text)
        except IntegrityError:  # concurrent retry with the same client_msg_id
            async with sessions() as s:
                existing = await s.scalar(select(Message)
                                          .where(Message.client_msg_id == client_msg_id))
            return Accepted(existing.run_id, existing.id, duplicate=True)

        task = asyncio.create_task(
            self.runtime.execute(RunRequest(run_id=run_id, chat_id=chat_id, principal=principal)),
            name=f"run-{run_id}")
        self.tasks[run_id] = task

        def done(_t, rid=run_id, cid=chat_id):
            self.tasks.pop(rid, None)
            for cb in self.on_run_done:
                try:
                    cb(cid)
                except Exception:  # noqa: BLE001 — listeners must not break runs
                    pass

        task.add_done_callback(done)
        return Accepted(run_id, msg_id)

    async def cancel(self, run_id: uuid.UUID) -> bool:
        task = self.tasks.get(run_id)
        if not task:
            return False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return True

    async def shutdown(self) -> None:
        for run_id in list(self.tasks):
            await self.cancel(run_id)


def _title_from(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 60 else line[:57].rstrip() + "…"
