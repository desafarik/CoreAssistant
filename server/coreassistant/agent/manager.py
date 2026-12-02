"""Run manager: accepts a user message, creates a Run and executes it in the background.

The run lives on the server regardless of the client connection (docs/ARCHITECTURE.md,
D.2.2). Runs are asyncio tasks inside the api process. A run that was waiting for an
approval when the server stopped is continued by ``resume_after_approval`` once the
user decides.
"""

import asyncio
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from coreassistant.agent.approvals import Decision as Verdict
from coreassistant.agent.runtime import AgentRuntime, Resume, RunRequest
from coreassistant.agent.store import RunStore
from coreassistant.db.models import Approval, Chat, Message, Run, utcnow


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
        self._closing = False

    async def recover(self) -> int:
        """Runs left unfinished by a previous process cannot continue as such. One that
        was waiting for an approval continues as a new run after the decision."""
        async with self.store.sessions.begin() as s:
            res = await s.execute(
                update(Run).where(Run.status.in_(("queued", "running")))
                .values(status="failed", error="Прерван перезапуском сервера",
                        finished_at=utcnow()))
            res2 = await s.execute(
                update(Run).where(Run.status == "awaiting_approval")
                .values(status="failed", finished_at=utcnow(),
                        error="Прерван перезапуском сервера; после решения по подтверждению "
                              "ход продолжится"))
        return (res.rowcount or 0) + (res2.rowcount or 0)

    async def resume_after_approval(self, row: Approval) -> uuid.UUID | None:
        """ApprovalBroker.on_orphan: the user decided an approval whose run is gone."""
        if self.runtime.kill_switch or row.chat_id is None:
            return None
        async with self.store.sessions() as s:
            old = await s.get(Run, row.run_id)
        if old is None or row.status not in ("approved", "rejected"):
            return None
        args = row.decided_args if row.status == "approved" else row.args
        verdict = Verdict(row.status, dict(args or {}), row.comment)
        run_id = uuid.uuid4()
        async with self.store.sessions.begin() as s:
            if await s.get(Chat, row.chat_id) is None:
                return None
            s.add(Run(id=run_id, chat_id=row.chat_id, principal=old.principal, status="queued",
                      tainted=old.tainted,
                      budget={"max_iterations": self.runtime.budget.max_iterations,
                              "deadline_s": self.runtime.budget.deadline_s,
                              "resumes": str(old.id)}))
        req = RunRequest(run_id=run_id, chat_id=row.chat_id, principal=old.principal,
                         tainted=old.tainted,
                         resume=Resume(row.id, row.call_id, row.tool_id, verdict))
        self._start(req)
        return run_id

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

        self._start(RunRequest(run_id=run_id, chat_id=chat_id, principal=principal))
        return Accepted(run_id, msg_id)

    def _start(self, req: RunRequest) -> asyncio.Task:
        run_id, chat_id = req.run_id, req.chat_id
        task = asyncio.create_task(self.runtime.execute(req), name=f"run-{run_id}")
        self.tasks[run_id] = task

        def done(_t, rid=run_id, cid=chat_id):
            self.tasks.pop(rid, None)
            if self._closing:  # no new background work while the server stops
                return
            for cb in self.on_run_done:
                try:
                    cb(cid)
                except Exception:  # noqa: BLE001 — listeners must not break runs
                    pass

        task.add_done_callback(done)
        return task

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
        self._closing = True
        if self.runtime.approvals is not None:
            self.runtime.approvals.shutting_down = True
        for run_id in list(self.tasks):
            await self.cancel(run_id)


def _title_from(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 60 else line[:57].rstrip() + "…"
