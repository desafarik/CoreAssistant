"""Notifications: stored, pushed to the panel (WebSocket event) and to Telegram."""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Notification

log = logging.getLogger(__name__)
SYSTEM_RUN = uuid.UUID(int=0)  # run_id of non-run events in run_events


class NotificationService:
    def __init__(self, sessions: async_sessionmaker, run_store):
        self.sessions = sessions
        self.run_store = run_store
        self.channels: list = []  # objects with async deliver(notification, buttons) -> dict

    async def send(self, kind: str, title: str, body: str = "", *, link: str = "",
                   data: dict | None = None, buttons: list | None = None) -> Notification:
        n = Notification(kind=kind, title=title[:300], body=body, link=link, data=data or {},
                         channels={})
        async with self.sessions.begin() as s:
            s.add(n)
        await self.run_store.append_event(SYSTEM_RUN, None, "notification", {
            "id": str(n.id), "kind": kind, "title": n.title, "body": body[:1000], "link": link,
            "data": data or {}})
        results = {}
        for ch in self.channels:
            try:
                results[ch.name] = await ch.deliver(n, buttons or [])
            except Exception as e:  # noqa: BLE001 — a dead channel must not break the caller
                log.warning("notification channel %s failed: %s", ch.name, e)
                results[ch.name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
        if results:
            async with self.sessions.begin() as s:
                await s.execute(update(Notification).where(Notification.id == n.id)
                                .values(channels=results))
            n.channels = results
        return n

    async def list_items(self, limit: int = 50, unread_only: bool = False) -> list[Notification]:
        async with self.sessions() as s:
            q = select(Notification)
            if unread_only:
                q = q.where(Notification.read_at.is_(None))
            return list((await s.execute(q.order_by(Notification.created_at.desc())
                                         .limit(limit))).scalars())

    async def unread(self) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count(Notification.id))
                                      .where(Notification.read_at.is_(None))))

    async def mark_read(self, ids: list[uuid.UUID] | None = None) -> None:
        async with self.sessions.begin() as s:
            q = update(Notification).where(Notification.read_at.is_(None))
            if ids:
                q = q.where(Notification.id.in_(ids))
            await s.execute(q.values(read_at=datetime.now(UTC)))
