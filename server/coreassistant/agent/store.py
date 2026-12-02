"""Persistence of runs, steps, events and messages; publication to the event bus."""

import asyncio
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Chat, LLMCall, Message, Run, RunEvent, RunStep
from coreassistant.events.bus import EventBus


def _now() -> datetime:
    return datetime.now(UTC)


class RunStore:
    def __init__(self, sessions: async_sessionmaker, bus: EventBus):
        self.sessions = sessions
        self.bus = bus

    async def get_run(self, run_id: uuid.UUID) -> Run | None:
        async with self.sessions() as s:
            return await s.get(Run, run_id)

    async def set_status(self, run_id: uuid.UUID, status: str) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Run).where(Run.id == run_id).values(status=status))

    async def mark_tainted(self, run_id: uuid.UUID) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Run).where(Run.id == run_id).values(tainted=True))

    async def finish_run(self, run_id: uuid.UUID, status: str, error: str | None = None) -> dict:
        usage = await self.run_usage(run_id)
        async with self.sessions.begin() as s:
            await s.execute(update(Run).where(Run.id == run_id).values(
                status=status, error=error, usage=usage, finished_at=_now()))
        return usage

    async def run_usage(self, run_id: uuid.UUID) -> dict:
        async with self.sessions() as s:
            row = (await s.execute(
                select(func.count(LLMCall.id), func.coalesce(func.sum(LLMCall.prompt_tokens), 0),
                       func.coalesce(func.sum(LLMCall.completion_tokens), 0),
                       func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                .where(LLMCall.run_id == run_id)
            )).one()
        return {"llm_calls": row[0], "prompt_tokens": int(row[1]),
                "completion_tokens": int(row[2]), "cost_usd": round(float(row[3]), 6)}

    async def start_step(self, run_id: uuid.UUID, idx: int, kind: str, data: dict) -> uuid.UUID:
        step_id = uuid.uuid4()
        async with self.sessions.begin() as s:
            s.add(RunStep(id=step_id, run_id=run_id, idx=idx, kind=kind, data=data,
                          status="running"))
        return step_id

    async def finish_step(self, step_id: uuid.UUID, status: str, data: dict) -> None:
        async with self.sessions.begin() as s:
            step = await s.get(RunStep, step_id)
            if step:
                step.status = status
                step.data = {**step.data, **data}
                step.finished_at = _now()

    async def append_event(self, run_id: uuid.UUID, chat_id: uuid.UUID | None, type_: str,
                           data: dict) -> dict:
        async with self.sessions.begin() as s:
            ev = RunEvent(run_id=run_id, chat_id=chat_id, type=type_, data=data)
            s.add(ev)
            await s.flush()
            seq = ev.seq
        event = {"seq": seq, "ts": _now().isoformat(), "run_id": str(run_id),
                 "chat_id": str(chat_id) if chat_id else None, "type": type_, "data": data}
        self.bus.publish(event)
        return event

    async def events_after(self, after_seq: int, limit: int = 5000,
                           run_id: uuid.UUID | None = None) -> list[dict]:
        async with self.sessions() as s:
            q = select(RunEvent).where(RunEvent.seq > after_seq)
            if run_id:
                q = q.where(RunEvent.run_id == run_id)
            rows = (await s.execute(q.order_by(RunEvent.seq).limit(limit))).scalars().all()
        return [{"seq": r.seq, "ts": r.created_at.isoformat(), "run_id": str(r.run_id),
                 "chat_id": str(r.chat_id) if r.chat_id else None, "type": r.type,
                 "data": r.data} for r in rows]

    async def save_assistant_message(self, chat_id: uuid.UUID, run_id: uuid.UUID, content: str,
                                     meta: dict) -> uuid.UUID:
        msg_id = uuid.uuid4()
        async with self.sessions.begin() as s:
            s.add(Message(id=msg_id, chat_id=chat_id, role="assistant", content=content,
                          run_id=run_id, meta=meta))
            await s.execute(update(Chat).where(Chat.id == chat_id).values(updated_at=_now()))
        return msg_id


class EventEmitter:
    """Emits events for one run. Consecutive tokens are coalesced (≤ every 80 ms or
    200 chars) so the event log does not get one row per token."""

    FLUSH_INTERVAL_S = 0.08
    FLUSH_CHARS = 200

    def __init__(self, store: RunStore, run_id: uuid.UUID, chat_id: uuid.UUID | None):
        self.store, self.run_id, self.chat_id = store, run_id, chat_id
        self._buf: list[str] = []
        self._buf_type = "token"
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()  # keeps event order between the timer and the run
        self._timer: asyncio.Task | None = None

    async def text(self, type_: str, chunk: str) -> None:
        if self._buf and type_ != self._buf_type:
            await self.flush()
        self._buf_type = type_
        self._buf.append(chunk)
        if (time.monotonic() - self._last_flush >= self.FLUSH_INTERVAL_S
                or sum(map(len, self._buf)) >= self.FLUSH_CHARS):
            await self.flush()
        elif self._timer is None or self._timer.done():
            # Without a timer the tail of the text would wait for the next token,
            # so the client's text "freezes" whenever the model pauses.
            self._timer = asyncio.create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await asyncio.sleep(self.FLUSH_INTERVAL_S)
        await self.flush()

    async def _flush_locked(self) -> None:
        if self._buf:
            text, self._buf = "".join(self._buf), []
            await self.store.append_event(self.run_id, self.chat_id, self._buf_type,
                                          {"text": text})
        self._last_flush = time.monotonic()

    async def flush(self) -> None:
        async with self._lock:
            await self._flush_locked()

    async def emit(self, type_: str, data: dict) -> None:
        async with self._lock:
            await self._flush_locked()
            await self.store.append_event(self.run_id, self.chat_id, type_, data)

    def close(self) -> None:
        if self._timer and not self._timer.done():
            self._timer.cancel()
