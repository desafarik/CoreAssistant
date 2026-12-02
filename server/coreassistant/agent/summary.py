"""Rolling chat summary: old messages are folded into ``chats.summary``.

The context holds the summary plus the messages after ``chats.summary_upto``. Once
there are more than ``limit`` of them, the oldest are folded into the summary and only
the last ``limit // 2`` stay verbatim — the window oscillates between half and full,
so a long chat never silently loses its beginning. Runs as a durable job after a turn.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from coreassistant.agent.context import load_prompt
from coreassistant.db.models import Chat, Message
from coreassistant.llm.types import CallContext

log = logging.getLogger(__name__)
MSG_CHARS = 1500
SUMMARY_CHARS = 4000


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


class ChatSummarizer:
    def __init__(self, sessions, gateway, context, *, role: str = "summarize"):
        self.sessions = sessions
        self.gateway = gateway
        self.context = context  # ContextBuilder: history_messages is the live window size
        self.role = role
        self.jobs = None
        self.worker = None
        self._bg: set[asyncio.Task] = set()

    @property
    def limit(self) -> int:
        return self.context.history_messages

    @property
    def keep(self) -> int:
        return max(2, self.limit // 2)

    async def unsummarized(self, chat_id: uuid.UUID) -> int:
        async with self.sessions() as s:
            upto = await s.scalar(select(Chat.summary_upto).where(Chat.id == chat_id))
            q = select(func.count(Message.id)).where(Message.chat_id == chat_id)
            if upto is not None:
                q = q.where(Message.created_at > upto)
            return await s.scalar(q) or 0

    def notify(self, chat_id: uuid.UUID) -> None:
        """RunManager.on_run_done: enqueue a summary job when the window overflows."""
        t = asyncio.create_task(self._maybe_enqueue(chat_id))
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def _maybe_enqueue(self, chat_id: uuid.UUID) -> None:
        try:
            if await self.unsummarized(chat_id) <= self.limit:
                return
            if self.jobs is None:
                await self.summarize(chat_id)
                return
            await self.jobs.enqueue("chat.summarize", {"chat_id": str(chat_id)},
                                    dedupe_key=f"summary:{chat_id}")
            if self.worker is not None:
                self.worker.wake()
        except Exception:  # noqa: BLE001 — never break a run over the summary
            log.exception("chat summary scheduling failed")

    async def handle_job(self, payload: dict) -> dict:
        return await self.summarize(uuid.UUID(payload["chat_id"]))

    async def summarize(self, chat_id: uuid.UUID) -> dict:
        async with self.sessions() as s:
            chat = await s.get(Chat, chat_id)
            if chat is None:
                return {"skipped": "chat deleted"}
            old_summary, upto = chat.summary or "", chat.summary_upto
            q = select(Message).where(Message.chat_id == chat_id)
            if upto is not None:
                q = q.where(Message.created_at > upto)
            rows = (await s.execute(q.order_by(Message.created_at, Message.id))).scalars().all()
        if len(rows) <= self.limit:
            return {"skipped": "window not full", "messages": len(rows)}
        fold = rows[:len(rows) - self.keep]
        transcript = "\n\n".join(
            f"{'Пользователь' if m.role == 'user' else 'Ассистент'}: {_clip(m.content)}"
            for m in fold if m.role in ("user", "assistant"))
        user = (f"Прежняя сводка:\n{old_summary}\n\n" if old_summary else "") + \
            f"Новые сообщения:\n\n{transcript}"
        res = await self.gateway.complete(
            self.role, [{"role": "system", "content": load_prompt("summarize")},
                        {"role": "user", "content": user}],
            ctx=CallContext(principal="summary"))
        text = (res.content or "").strip()
        if not text:
            raise RuntimeError("модель вернула пустую сводку")  # retried by the queue
        text = text[:SUMMARY_CHARS]
        async with self.sessions.begin() as s:
            # optimistic: another summary may have landed meanwhile
            cond = Chat.summary_upto.is_(None) if upto is None else Chat.summary_upto == upto
            res2 = await s.execute(update(Chat).where(Chat.id == chat_id, cond)
                                   .values(summary=text, summary_upto=fold[-1].created_at))
        if not res2.rowcount:
            return {"skipped": "concurrent summary"}
        return {"folded": len(fold), "kept": len(rows) - len(fold), "chars": len(text)}


def _clip(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MSG_CHARS else text[:MSG_CHARS] + "…"
