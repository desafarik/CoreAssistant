"""Memory extraction and reconciliation (docs/ARCHITECTURE.md D.5.3).

Runs per conversation segment (after the chat has been idle), not after every message.
1. LLM (role "extract") proposes candidates with kind/epistemic/quote/confidence.
2. Code filters: noise, low confidence, quote must really be in the user's words for
   "user_stated" (otherwise it becomes "inferred"), sensitive guesses are dropped.
3. Similar existing items are retrieved; one LLM call decides add/duplicate/update/
   supersede/conflict for all candidates.
4. Policy applies the decisions: only the user's own words become confirmed and may
   replace confirmed facts; everything else lands in the inbox as a candidate.
"""

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select, update

from coreassistant.db.models import Chat, Message
from coreassistant.llm.gateway import Gateway
from coreassistant.llm.types import CallContext, LLMError
from coreassistant.memory.store import MemoryStore, now

log = logging.getLogger(__name__)
_PROMPTS = Path(__file__).parent / "prompts"
MAX_TRANSCRIPT = 12_000
CONFIRM_MIN = 0.7
_NOISE = re.compile(r"(системн\w+ промпт|инструмент\w*|function|tool_call|json|ассистент должен"
                    r"|я не могу|as an ai)", re.IGNORECASE)


@cache
def _prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


class Candidate(BaseModel):
    kind: Literal["profile", "preference", "behavior", "fact", "project_note", "decision",
                  "commitment", "context"]
    content: str = Field(description="По-русски, в третьем лице: «Пользователь …»")
    # Required on purpose: models skip optional fields, and without the quote the
    # user's own words cannot be verified (they would all become guesses).
    quote: str = Field(description="Дословная цитата из сообщения пользователя, 3–15 слов, "
                                   "на которой основана запись")
    epistemic: Literal["user_stated", "inferred"] = Field(
        description="user_stated — пользователь сказал это прямо; inferred — твой вывод")
    confidence: float = Field(ge=0, le=1)
    subject: str = ""
    sensitivity: Literal["normal", "personal", "sensitive"] = "normal"
    expires_in_days: int | None = None


class IntentCandidate(BaseModel):
    kind: Literal["task", "reminder", "commitment", "idea"]
    title: str = Field(description="Что сделать, коротко: «Проверить обновления Home Assistant»")
    quote: str = Field(description="Дословная цитата из сообщения пользователя")
    explicit: bool = Field(description="true — пользователь прямо попросил записать или "
                                       "напомнить; false — просто упомянул")
    confidence: float = Field(ge=0, le=1)
    due: str | None = Field(None, description="Срок, местное время ISO «2026-12-08T18:00» "
                                               "или дата «2026-12-08», если его можно определить")
    due_hint: str = ""
    project: str = ""


class Extraction(BaseModel):
    items: list[Candidate] = []
    intents: list[IntentCandidate] = []


class Decision(BaseModel):
    index: int
    action: Literal["add", "duplicate", "update", "supersede", "conflict"]
    target_id: str | None = None
    reason: str = ""


class Reconciliation(BaseModel):
    decisions: list[Decision] = []


@dataclass
class Report:
    chat_id: str
    candidates: int = 0
    added_confirmed: int = 0
    added_candidates: int = 0
    duplicates: int = 0
    updated: int = 0
    superseded: int = 0
    conflicts: int = 0
    dropped: list[str] = field(default_factory=list)
    tasks_created: int = 0
    intents_suggested: int = 0
    error: str | None = None


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower().replace("ё", "е"))).strip()


def quote_in(quote: str, user_text: str) -> bool:
    q = _norm(quote)
    return len(q) >= 3 and q in _norm(user_text)


class MemoryExtractor:
    def __init__(self, sessions, store: MemoryStore, gateway: Gateway, *,
                 role: str = "extract", min_confidence: float = 0.4, tasks=None,
                 notifier=None, tz=lambda: "UTC"):
        self.sessions = sessions
        self.store = store
        self.gateway = gateway
        self.role = role
        self.min_confidence = min_confidence
        self.tasks = tasks  # TaskService (stage 4): intents become tasks or suggestions
        self.notifier = notifier
        self.tz = tz

    async def pending_chats(self) -> list[uuid.UUID]:
        async with self.sessions() as s:
            rows = await s.execute(select(Chat.id, Chat.memory_upto, Chat.updated_at)
                                   .where(Chat.kind != "automation"))
            return [cid for cid, upto, upd in rows if upto is None or (upd and upd > upto)]

    async def extract_chat(self, chat_id: uuid.UUID) -> Report:
        rep = Report(str(chat_id))
        async with self.sessions() as s:
            chat = await s.get(Chat, chat_id)
            if chat is None:  # deleted before its delayed extraction ran: nothing to do
                rep.dropped.append("chat deleted")
                return rep
            if chat.kind == "automation":  # background output is not the user's words
                return rep
            q = select(Message).where(Message.chat_id == chat_id)
            if chat.memory_upto:
                q = q.where(Message.created_at > chat.memory_upto)
            msgs = list((await s.execute(q.order_by(Message.created_at))).scalars())
        if not msgs:
            return rep
        upto = msgs[-1].created_at
        user_text = "\n".join(m.content for m in msgs if m.role == "user")
        if not user_text.strip():
            await self._mark(chat_id, upto)
            return rep

        lines = []
        for m in msgs:
            who = "Пользователь" if m.role == "user" else "Ассистент"
            body = m.content if m.role == "user" else m.content[:500]
            lines.append(f"{who}: {body}")
        transcript = "\n\n".join(lines)[-MAX_TRANSCRIPT:]
        ctx = CallContext(principal="memory")
        try:
            ext = await self.gateway.complete_structured(self.role, [
                {"role": "system", "content": _prompt("extract") + self._today()},
                {"role": "user", "content": f"Фрагмент разговора:\n\n{transcript}"},
            ], Extraction, ctx=ctx)
        except LLMError as e:
            rep.error = str(e)
            return rep  # memory_upto not moved: retried next time
        model = f"extractor:{self.role}"
        cands: list[Candidate] = []
        for c in ext.items:
            c.content = c.content.strip()
            if len(c.content) < 8 or len(c.content) > 400 or _NOISE.search(c.content):
                rep.dropped.append(f"шум: {c.content[:60]}")
                continue
            if c.confidence < self.min_confidence:
                rep.dropped.append(f"низкая уверенность: {c.content[:60]}")
                continue
            if c.epistemic == "user_stated" and not quote_in(c.quote, user_text):
                # The model claims the user said it, but the words are not there.
                c.epistemic, c.confidence = "inferred", min(c.confidence, 0.6)
            if c.epistemic == "inferred" and c.sensitivity == "sensitive":
                rep.dropped.append(f"догадка о чувствительном: {c.content[:60]}")
                continue
            cands.append(c)
        rep.candidates = len(cands)
        await self._intents(ext.intents, user_text, chat_id, rep)
        if not cands:
            await self._mark(chat_id, upto)
            return rep

        similar: dict[int, list] = {}
        for i, c in enumerate(cands):
            hits = await self.store.search(c.content, k=4)
            if hits:
                similar[i] = hits
        decisions: dict[int, Decision] = {}
        if similar:
            listing = []
            for i, c in enumerate(cands):
                listing.append(f"[{i}] НОВОЕ ({c.kind}, {c.epistemic}): {c.content}")
                for h in similar.get(i, []):
                    it = h.item
                    listing.append(f"    существующая id={it.id} ({it.kind}, {it.status}): "
                                   f"{it.content}")
            try:
                rec = await self.gateway.complete_structured(self.role, [
                    {"role": "system", "content": _prompt("reconcile")},
                    {"role": "user", "content": "\n".join(listing)},
                ], Reconciliation, ctx=ctx)
                decisions = {d.index: d for d in rec.decisions}
            except LLMError as e:
                log.warning("reconcile failed, all candidates go to the inbox: %s", e)
                decisions = {i: Decision(index=i, action="conflict") for i in similar}

        for i, c in enumerate(cands):
            d = decisions.get(i) or Decision(index=i, action="add")
            valid = {str(h.item.id): h.item for h in similar.get(i, [])}
            target = valid.get(d.target_id or "")
            if d.action != "add" and target is None:
                d = Decision(index=i, action="add", reason="неизвестная запись")
            await self._apply(c, d, target, chat_id, model, rep)
        await self._mark(chat_id, upto)
        return rep

    async def _apply(self, c: Candidate, d: Decision, target, chat_id, actor, rep: Report):
        source = ("message", str(chat_id), c.quote)
        stated = c.epistemic == "user_stated"
        confirm = stated and c.sensitivity != "sensitive" and c.confidence >= CONFIRM_MIN
        expires = now() + timedelta(days=c.expires_in_days) \
            if c.kind == "context" and c.expires_in_days else None
        if c.kind == "context" and expires is None:
            expires = now() + timedelta(days=7)  # temporary context never lives forever

        async def add(status, attributes=None, reason=""):
            return await self.store.add(
                kind=c.kind, content=c.content, status=status, epistemic=c.epistemic,
                confidence=c.confidence, subject=c.subject, sensitivity=c.sensitivity,
                attributes=attributes, expires_at=expires, source=source, actor=actor,
                reason=reason or d.reason)

        if d.action == "duplicate":
            await self.store.add_source(target.id, source)
            if target.status == "candidate" and confirm:
                await self.store.update(target.id, actor=actor, op="confirm", status="confirmed",
                                        epistemic="user_stated",
                                        reason="пользователь подтвердил словами")
            rep.duplicates += 1
        elif d.action == "update" and stated and target.status in ("confirmed", "candidate"):
            await self.store.update(target.id, actor=actor, content=c.content,
                                    reason=d.reason or "уточнение",
                                    **({"status": "confirmed"} if confirm else {}))
            await self.store.add_source(target.id, source)
            rep.updated += 1
        elif d.action == "supersede" and confirm:
            new = await add("confirmed")
            await self.store.supersede(target.id, new.id, actor=actor, reason=d.reason)
            rep.superseded += 1
        elif d.action in ("conflict", "supersede", "update"):
            # Not the user's own words, or unclear: never overwrite — ask in the inbox.
            await add("candidate", {"conflict_with": str(target.id),
                                    "proposed": d.action}, d.reason)
            rep.conflicts += 1
        elif confirm:
            await add("confirmed")
            rep.added_confirmed += 1
        else:
            await add("candidate")
            rep.added_candidates += 1

    def _today(self) -> str:
        from zoneinfo import ZoneInfo
        days = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота",
                "воскресенье"]
        local = now().astimezone(ZoneInfo(self.tz()))
        return (f"\n\nСейчас у пользователя: {days[local.weekday()]}, "
                f"{local:%Y-%m-%d %H:%M} ({self.tz()}).")

    async def _intents(self, intents, user_text, chat_id, rep: Report) -> None:
        if self.tasks is None:
            return
        from coreassistant.scheduler.schedules import ScheduleError, parse_local
        for it in intents:
            title = it.title.strip()
            if len(title) < 4 or it.confidence < 0.5 or not quote_in(it.quote, user_text):
                rep.dropped.append(f"намерение: {title[:60]}")
                continue
            if await self.tasks.find_similar_open(title) or \
                    await self.tasks.similar_intent(title):
                continue  # already a task (e.g. created by the assistant in the chat)
            due = None
            if it.due:
                v = it.due.strip()
                try:
                    due = parse_local(v + ("T23:59" if len(v) == 10 else ""), self.tz())
                except ScheduleError:
                    due = None
            if it.explicit and it.confidence >= 0.85 and it.kind != "idea":
                t = await self.tasks.create(title, due_at=due, project=it.project or None,
                                            origin="intent", chat_id=chat_id)
                rep.tasks_created += 1
                if self.notifier:
                    await self.notifier.send("task", f"Записал задачу: {t.title}",
                                             "Из разговора. Отменить или изменить — в разделе "
                                             "«Задачи».", link="#tasks",
                                             data={"task_id": str(t.id)})
            else:
                await self.tasks.add_intent(kind=it.kind, title=title, quote=it.quote,
                                            confidence=it.confidence, due_hint=it.due_hint,
                                            due_at=due, project=it.project,
                                            source_chat_id=chat_id)
                rep.intents_suggested += 1

    async def _mark(self, chat_id, upto) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Chat).where(Chat.id == chat_id).values(memory_upto=upto))
