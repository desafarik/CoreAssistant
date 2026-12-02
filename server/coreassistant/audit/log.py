"""Append-only audit log with a hash chain (docs/ARCHITECTURE.md D.8.5).

Every row stores ``hash = sha256(prev_hash + canonical(record))``. Changing, deleting or
inserting a row in the middle breaks the chain, which ``verify()`` detects.
The chain is serialized with an in-process lock (single api process); a multi-process
setup needs a DB advisory lock here.
"""

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import ActionLog

GENESIS = "0" * 64
MAX_DETAIL = 2000


def _ts(dt: datetime) -> str:
    if dt.tzinfo is None:  # SQLite returns naive UTC
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clip(value):
    if isinstance(value, str) and len(value) > MAX_DETAIL:
        return value[:MAX_DETAIL] + "…"
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v) for v in value[:50]]
    return value


def canonical(row: ActionLog | dict) -> str:
    get = row.get if isinstance(row, dict) else (lambda k: getattr(row, k))
    run_id = get("run_id")
    rec = {"at": _ts(get("at")), "actor": get("actor"), "kind": get("kind"),
           "run_id": str(run_id) if run_id else None, "target": get("target"),
           "status": get("status"), "risk": get("risk"), "details": get("details")}
    return json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(prev_hash: str, row) -> str:
    return hashlib.sha256((prev_hash + canonical(row)).encode()).hexdigest()


class AuditLog:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions
        self._lock = asyncio.Lock()

    async def write(self, actor: str, kind: str, *, target: str = "", status: str = "",
                    risk: int | None = None, run_id: uuid.UUID | str | None = None,
                    details: dict | None = None) -> int:
        if isinstance(run_id, str):
            run_id = uuid.UUID(run_id)
        # Round-trip through JSON so the hashed form equals what the DB returns.
        details = json.loads(json.dumps(_clip(details or {}), ensure_ascii=False, default=str))
        async with self._lock, self.sessions.begin() as s:
            prev = await s.scalar(select(ActionLog.hash).order_by(ActionLog.id.desc()).limit(1))
            row = ActionLog(at=datetime.now(UTC), actor=actor, kind=kind, run_id=run_id,
                            target=target[:300], status=status, risk=risk, details=details,
                            prev_hash=prev or GENESIS, hash="")
            row.hash = digest(row.prev_hash, row)
            s.add(row)
            await s.flush()
            return row.id

    async def verify(self) -> dict:
        prev, checked = GENESIS, 0
        async with self.sessions() as s:
            result = await s.stream_scalars(select(ActionLog).order_by(ActionLog.id))
            async for row in result:
                if row.prev_hash != prev or digest(prev, row) != row.hash:
                    return {"ok": False, "checked": checked, "broken_at": row.id}
                prev, checked = row.hash, checked + 1
        return {"ok": True, "checked": checked, "broken_at": None}

    async def list(self, *, kind: str | None = None, limit: int = 100,
                   before_id: int | None = None) -> list[dict]:
        async with self.sessions() as s:
            q = select(ActionLog)
            if kind:
                q = q.where(ActionLog.kind == kind)
            if before_id:
                q = q.where(ActionLog.id < before_id)
            rows = (await s.execute(q.order_by(ActionLog.id.desc()).limit(limit))).scalars().all()
        return [{"id": r.id, "at": _ts(r.at), "actor": r.actor, "kind": r.kind,
                 "run_id": str(r.run_id) if r.run_id else None, "target": r.target,
                 "status": r.status, "risk": r.risk, "details": r.details, "hash": r.hash}
                for r in rows]
