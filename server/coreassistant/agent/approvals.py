"""Approvals: a tool call that needs the user's decision pauses the run until decided.

Stage 2: the run waits in-process (an asyncio future per approval). A server restart
fails waiting runs (RunManager.recover) and expires their approvals. Durable resume
after restart arrives with the worker process (stage 4).
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jsonschema
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Approval

FINAL = ("approved", "rejected", "expired", "cancelled")


@dataclass(slots=True)
class Decision:
    status: str  # approved | rejected | expired | cancelled
    args: dict
    comment: str | None = None


class ApprovalError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class ApprovalBroker:
    def __init__(self, sessions: async_sessionmaker, *, timeout_s: float = 900):
        self.sessions = sessions
        self.timeout_s = timeout_s
        self._futures: dict[uuid.UUID, asyncio.Future] = {}
        self.listeners: list = []  # async callbacks(Approval) — notifications
        self._bg: set[asyncio.Task] = set()
        self._schemas: dict[uuid.UUID, dict] = {}

    async def expire_all_pending(self) -> int:
        """On startup: nobody is waiting for old approvals anymore."""
        async with self.sessions.begin() as s:
            res = await s.execute(update(Approval).where(Approval.status == "pending")
                                  .values(status="expired", decided_at=_now()))
        return res.rowcount or 0

    async def request(self, *, run_id: uuid.UUID, chat_id: uuid.UUID | None, call_id: str,
                      tool_id: str, risk: int, args: dict, input_schema: dict, reason: str,
                      explanation: str) -> Approval:
        row = Approval(run_id=run_id, chat_id=chat_id, call_id=call_id, tool_id=tool_id,
                       risk=risk, args=args, reason=reason, explanation=explanation[:2000],
                       status="pending", expires_at=_now() + timedelta(seconds=self.timeout_s))
        async with self.sessions.begin() as s:
            s.add(row)
        self._futures[row.id] = asyncio.get_running_loop().create_future()
        self._schemas[row.id] = input_schema
        for cb in self.listeners:
            t = asyncio.create_task(cb(row))
            self._bg.add(t)
            t.add_done_callback(self._bg.discard)
        return row

    async def wait(self, approval_id: uuid.UUID) -> Decision:
        fut = self._futures[approval_id]
        try:
            return await asyncio.wait_for(asyncio.shield(fut), self.timeout_s)
        except TimeoutError:
            await self._finish(approval_id, "expired")
            return Decision("expired", {})
        except asyncio.CancelledError:
            await asyncio.shield(self._finish(approval_id, "cancelled"))
            raise
        finally:
            self._futures.pop(approval_id, None)
            self._schemas.pop(approval_id, None)

    async def decide(self, approval_id: uuid.UUID, *, approve: bool, by: uuid.UUID | None,
                     args: dict | None = None, comment: str | None = None) -> Approval:
        async with self.sessions.begin() as s:
            row = await s.get(Approval, approval_id, with_for_update=True)
            if row is None:
                raise LookupError("approval not found")
            if row.status != "pending":
                raise ApprovalError(f"решение уже принято: {row.status}")
            if _aware(row.expires_at) < _now() or approval_id not in self._futures:
                row.status, row.decided_at = "expired", _now()
                raise ApprovalError("срок подтверждения истёк или ход уже завершён")
            final_args = row.args
            if approve and args is not None:
                try:
                    jsonschema.validate(args, self._schemas.get(approval_id) or {})
                except jsonschema.ValidationError as e:
                    raise ApprovalError(f"аргументы не подходят: {e.message}") from None
                final_args = args
            row.status = "approved" if approve else "rejected"
            row.decided_args = final_args if approve else None
            row.comment, row.decided_by, row.decided_at = comment, by, _now()
        fut = self._futures.get(approval_id)
        if fut and not fut.done():
            fut.set_result(Decision(row.status, final_args, comment))
        return row

    async def _finish(self, approval_id: uuid.UUID, status: str) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Approval).where(Approval.id == approval_id,
                                                   Approval.status == "pending")
                            .values(status=status, decided_at=_now()))

    async def list(self, status: str | None = None, limit: int = 100) -> list[Approval]:
        async with self.sessions() as s:
            q = select(Approval)
            if status:
                q = q.where(Approval.status == status)
            return list((await s.execute(q.order_by(Approval.created_at.desc()).limit(limit)))
                        .scalars())
