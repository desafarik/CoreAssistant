"""Durable job queue on the database.

Postgres: claiming uses ``FOR UPDATE SKIP LOCKED`` so several executors never take the
same job. Failed jobs are retried with exponential backoff; jobs whose executor died
(no heartbeat) are put back into the queue.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Job

STALE_AFTER = timedelta(minutes=10)


def now() -> datetime:
    return datetime.now(UTC)


class JobQueue:
    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions
        self.worker_id = f"w-{uuid.uuid4().hex[:8]}"

    @property
    def _pg(self) -> bool:
        return self.sessions.kw["bind"].dialect.name == "postgresql"

    async def enqueue(self, kind: str, payload: dict | None = None, *,
                      run_after: datetime | None = None, dedupe_key: str | None = None,
                      max_attempts: int = 3) -> int:
        """With ``dedupe_key``, a still-queued job of the same key is moved instead of
        duplicated (debounce)."""
        run_after = run_after or now()
        async with self.sessions.begin() as s:
            if dedupe_key:
                existing = await s.scalar(select(Job).where(
                    Job.dedupe_key == dedupe_key, Job.status == "queued"))
                if existing:
                    existing.run_after, existing.payload = run_after, payload or {}
                    return existing.id
            job = Job(kind=kind, payload=payload or {}, dedupe_key=dedupe_key, status="queued",
                      run_after=run_after, max_attempts=max_attempts)
            s.add(job)
            await s.flush()
            return job.id

    async def claim(self, limit: int = 4, kinds: tuple | None = None) -> list[Job]:
        async with self.sessions.begin() as s:
            q = select(Job).where(Job.status == "queued", Job.run_after <= now())
            if kinds:
                q = q.where(Job.kind.in_(kinds))
            q = q.order_by(Job.run_after).limit(limit)
            if self._pg:
                q = q.with_for_update(skip_locked=True)
            jobs = list((await s.execute(q)).scalars())
            for j in jobs:
                j.status, j.locked_by, j.heartbeat_at = "running", self.worker_id, now()
                j.attempts += 1
            return jobs

    async def heartbeat(self, job_ids: list[int]) -> None:
        if job_ids:
            async with self.sessions.begin() as s:
                await s.execute(update(Job).where(Job.id.in_(job_ids)).values(heartbeat_at=now()))

    async def complete(self, job_id: int, result: dict | None = None) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(Job).where(Job.id == job_id).values(
                status="done", result=result or {}, finished_at=now(), error=None))

    async def fail(self, job_id: int, error: str) -> str:
        async with self.sessions.begin() as s:
            job = await s.get(Job, job_id)
            if job is None:
                return "missing"
            job.error = error[:2000]
            if job.attempts >= job.max_attempts:
                job.status, job.finished_at = "failed", now()
            else:
                job.status = "queued"
                job.run_after = now() + timedelta(seconds=30 * 2 ** (job.attempts - 1))
            job.locked_by = None
            return job.status

    async def recover_stale(self, *, all_running: bool = False) -> int:
        """Back to the queue: jobs whose executor stopped sending heartbeats (or, at
        start-up, every job left 'running' by a previous process)."""
        async with self.sessions.begin() as s:
            q = update(Job).where(Job.status == "running")
            if not all_running:
                q = q.where(Job.heartbeat_at < now() - STALE_AFTER)
            res = await s.execute(q.values(status="queued", locked_by=None, run_after=now()))
        return res.rowcount or 0

    async def list(self, limit: int = 100, status: str | None = None) -> list[Job]:
        async with self.sessions() as s:
            q = select(Job)
            if status:
                q = q.where(Job.status == status)
            return list((await s.execute(q.order_by(Job.id.desc()).limit(limit))).scalars())
