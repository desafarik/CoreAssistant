"""Executor: turns due schedules into jobs and runs jobs.

Runs inside the api process (single user). The queue itself is multi-executor safe,
so this loop can be moved into a separate process later without changes.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import select

from coreassistant.db.models import Schedule
from coreassistant.scheduler.jobs import JobQueue, now
from coreassistant.scheduler.schedules import next_run

log = logging.getLogger(__name__)
Handler = Callable[[dict], Awaitable[dict | None]]

# schedule.kind -> job kind
SCHEDULE_JOB = {"reminder": "reminder", "automation": "automation", "digest": "digest",
                "memory.maintenance": "memory.maintenance", "monitor": "monitor"}


class Worker:
    def __init__(self, sessions, jobs: JobQueue, *, tz: Callable[[], str],
                 tick_s: float = 15.0, concurrency: int = 3,
                 paused_kinds: Callable[[], set] = lambda: set()):
        self.sessions = sessions
        self.jobs = jobs
        self.tz = tz
        self.tick_s = tick_s
        self.concurrency = concurrency
        self.paused_kinds = paused_kinds  # e.g. kill switch pauses "automation"
        self.handlers: dict[str, Handler] = {}
        self._task: asyncio.Task | None = None
        self._running: dict[int, asyncio.Task] = {}
        self._wake = asyncio.Event()

    def register(self, kind: str, handler: Handler) -> None:
        self.handlers[kind] = handler

    def wake(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        await self.jobs.recover_stale(all_running=True)
        self._task = asyncio.create_task(self._loop(), name="worker")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        for t in list(self._running.values()):
            t.cancel()
        for t in list(self._running.values()):
            with contextlib.suppress(BaseException):
                await t

    async def _loop(self) -> None:
        beat = 0.0
        while True:
            try:
                await self.fire_due_schedules()
                await self.run_ready_jobs()
                loop = asyncio.get_running_loop()
                if loop.time() - beat > 60:
                    beat = loop.time()
                    await self.jobs.heartbeat(list(self._running))
                    await self.jobs.recover_stale()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the loop must survive anything
                log.exception("worker tick failed")
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.tick_s)

    async def fire_due_schedules(self) -> int:
        fired = 0
        async with self.sessions.begin() as s:
            q = select(Schedule).where(Schedule.enabled.is_(True),
                                       Schedule.next_run_at.is_not(None),
                                       Schedule.next_run_at <= now())
            if self.sessions.kw["bind"].dialect.name == "postgresql":
                q = q.with_for_update(skip_locked=True)
            due = list((await s.execute(q)).scalars())
            for sch in due:
                sch.last_run_at = now()
                if sch.spec.get("type") == "once":  # fires exactly once
                    sch.enabled, sch.next_run_at = False, None
                    continue
                try:
                    sch.next_run_at = next_run(sch.spec, now(), self.tz())
                except Exception as e:  # noqa: BLE001 — broken spec: disable, keep visible
                    sch.enabled, sch.last_error, sch.next_run_at = False, str(e), None
                    continue
                if sch.next_run_at is None:
                    sch.enabled = False
        for sch in due:
            kind = SCHEDULE_JOB.get(sch.kind)
            if kind:
                await self.jobs.enqueue(kind, {"target_id": sch.target_id,
                                               "schedule_id": str(sch.id)},
                                        dedupe_key=f"{kind}:{sch.target_id}")
                fired += 1
        return fired

    async def run_ready_jobs(self) -> int:
        free = self.concurrency - len(self._running)
        if free <= 0:
            return 0
        paused = self.paused_kinds()
        kinds = tuple(k for k in self.handlers if k not in paused)
        if not kinds:
            return 0
        jobs = await self.jobs.claim(free, kinds)
        for job in jobs:
            self._running[job.id] = asyncio.create_task(self._run(job.id, job.kind, job.payload))
        return len(jobs)

    async def _run(self, job_id: int, kind: str, payload: dict) -> None:
        try:
            result = await self.handlers[kind](payload)
            await self.jobs.complete(job_id, result)
        except asyncio.CancelledError:
            await asyncio.shield(self.jobs.fail(job_id, "прервано остановкой сервера"))
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("job %s (%s) failed: %s", job_id, kind, e)
            await self.jobs.fail(job_id, f"{type(e).__name__}: {e}")
        finally:
            self._running.pop(job_id, None)

    async def drain(self, timeout: float = 10.0) -> None:  # noqa: ASYNC109
        """Tests/admin: fire schedules and run jobs until nothing is ready."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            await self.fire_due_schedules()
            started = await self.run_ready_jobs()
            if self._running:
                await asyncio.wait(list(self._running.values()), timeout=1)
            elif not started:
                return
