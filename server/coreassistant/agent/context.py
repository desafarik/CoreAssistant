"""Context Builder: system prompt + date/time + owner instructions + memory + the chat
summary (agent/summary.py) + the messages after it.
"""

import uuid
from datetime import datetime
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Chat, Message

_PROMPTS = Path(__file__).parent / "prompts"
_WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря"]


@cache
def load_prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def datetime_context(tz: str, now: datetime | None = None) -> str:
    """Ported from CrewAI Hub ``build_datetime_context``; timezone is a setting, not the host's."""
    now = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    return (f"Сегодня: {_WEEKDAYS[now.weekday()]}, {now.day} {_MONTHS[now.month - 1]} "
            f"{now.year} г. Местное время пользователя: {now:%H:%M} ({tz}).")


class ContextBuilder:
    def __init__(self, sessions: async_sessionmaker, *, tz: str, history_messages: int):
        self.sessions = sessions
        self.tz = tz
        self.history_messages = history_messages
        self.custom_instructions = ""  # set from the admin panel
        self.memory = None  # MemoryContext (stage 3)

    async def build(self, chat_id: uuid.UUID, principal: str = "secretary") -> list[dict]:
        async with self.sessions() as s:
            chat = await s.get(Chat, chat_id)
            q = select(Message).where(Message.chat_id == chat_id)
            if chat and chat.summary_upto is not None:
                q = q.where(Message.created_at > chat.summary_upto)  # the rest is in the summary
            # the summarizer keeps this at <= history_messages; the slack covers its lag
            rows = (await s.execute(
                q.order_by(Message.created_at.desc(), Message.id.desc())
                .limit(self.history_messages + self.history_messages // 2)
            )).scalars().all()
        system = load_prompt("system") + "\n\n" + datetime_context(self.tz)
        if self.custom_instructions.strip():
            system += ("\n\n## Инструкции владельца\n\n" + self.custom_instructions.strip())
        if principal.startswith("automation:"):
            system += ("\n\n## Фоновая автоматизация\n\nТы выполняешь поручение по расписанию, "
                       "пользователь сейчас не в разговоре. Не задавай вопросов и не предлагай "
                       "варианты: выполни и верни краткий итог — его пришлют пользователю "
                       "уведомлением. Не создавай новых автоматизаций.")
        if chat and chat.summary:
            system += "\n\nКраткое содержание более ранней части разговора:\n" + chat.summary
        history = [{"role": m.role, "content": m.content} for m in reversed(rows)
                   if m.role in ("user", "assistant")]
        if self.memory is not None:
            last_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
            block = await self.memory.build(last_user)
            if block:
                system += "\n\n" + block
        return [{"role": "system", "content": system}, *history]
