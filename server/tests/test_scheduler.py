from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base, Job, Schedule
from coreassistant.scheduler.jobs import JobQueue, now
from coreassistant.scheduler.schedules import ScheduleError, describe, next_run, validate
from coreassistant.scheduler.worker import Worker

TZ = "Europe/Moscow"  # UTC+3, no DST


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_next_run_variants():
    after = utc(2026, 12, 2, 6, 0)  # 09:00 MSK, Wednesday
    assert next_run({"type": "daily", "time": "08:30"}, after, TZ) == utc(2026, 12, 3, 5, 30)
    assert next_run({"type": "daily", "time": "10:00"}, after, TZ) == utc(2026, 12, 2, 7, 0)
    assert next_run({"type": "interval", "minutes": 90}, after, TZ) == utc(2026, 12, 2, 7, 30)
    # weekly: Monday & Friday 19:00 -> Friday 4th
    assert next_run({"type": "weekly", "days": [0, 4], "time": "19:00"}, after, TZ) == \
        utc(2026, 12, 4, 16, 0)
    assert next_run({"type": "once", "at": "2026-12-02T12:00"}, after, TZ) == utc(2026, 12, 2, 9)
    assert next_run({"type": "once", "at": "2026-12-01T12:00"}, after, TZ) is None


def test_validate_and_describe():
    for bad in ({"type": "daily", "time": "25:00"}, {"type": "interval", "minutes": 1},
                {"type": "weekly", "days": [7], "time": "10:00"}, {"type": "cron"}):
        with pytest.raises(ScheduleError):
            validate(bad, TZ)
    assert describe({"type": "weekly", "days": [4, 0], "time": "19:00"}, TZ) == "пн, пт в 19:00"
    assert describe({"type": "interval", "minutes": 120}, TZ) == "каждые 2 ч"


@pytest.fixture
async def sessions(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'j.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield make_sessionmaker(engine)
    await engine.dispose()


async def test_queue_dedupe_retry_and_recovery(sessions):
    q = JobQueue(sessions)
    a = await q.enqueue("x", {"n": 1}, dedupe_key="k", run_after=now() + timedelta(hours=1))
    b = await q.enqueue("x", {"n": 2}, dedupe_key="k")  # debounced into the same job
    assert a == b
    [job] = await q.claim()
    assert job.payload == {"n": 2} and job.attempts == 1
    assert await q.fail(job.id, "boom") == "queued"  # retry with backoff
    assert await q.claim() == []  # not before run_after
    async with sessions.begin() as s:
        (await s.get(Job, job.id)).run_after = now()
    [job] = await q.claim()
    assert await q.recover_stale(all_running=True) == 1  # executor died
    [job] = await q.claim()
    assert job.attempts == 3 and await q.fail(job.id, "boom") == "failed"


async def test_worker_fires_schedules_and_runs_handlers(sessions):
    q = JobQueue(sessions)
    calls = []

    async def handler(payload):
        calls.append(payload["target_id"])
        if payload["target_id"] == "bad":
            raise RuntimeError("nope")
        return {"ok": True}

    w = Worker(sessions, q, tz=lambda: TZ, tick_s=0.1)
    w.register("reminder", handler)
    async with sessions.begin() as s:
        s.add(Schedule(kind="reminder", target_id="t1", spec={"type": "once",
                       "at": (now() + timedelta(seconds=1)).isoformat()},
                       next_run_at=now() - timedelta(seconds=1)))
        s.add(Schedule(kind="reminder", target_id="bad", spec={"type": "interval",
                       "minutes": 60}, next_run_at=now() - timedelta(seconds=1)))
    await w.drain()
    assert sorted(calls) == ["bad", "t1"]
    async with sessions() as s:
        scheds = {x.target_id: x for x in (await s.execute(select(Schedule))).scalars()}
        jobs = {j.payload["target_id"]: j for j in (await s.execute(select(Job))).scalars()}
    assert scheds["t1"].enabled is False and scheds["t1"].next_run_at is None  # once
    nxt = scheds["bad"].next_run_at
    nxt = nxt if nxt.tzinfo else nxt.replace(tzinfo=UTC)
    assert nxt > now() + timedelta(minutes=59)
    assert jobs["t1"].status == "done" and jobs["bad"].status == "queued"  # will retry
    assert "nope" in jobs["bad"].error


async def test_paused_kinds_are_not_run(sessions):
    q = JobQueue(sessions)
    ran = []
    paused = {"automation"}
    w = Worker(sessions, q, tz=lambda: TZ, paused_kinds=lambda: paused)

    async def h(p):
        ran.append(p)

    w.register("automation", h)
    await q.enqueue("automation", {"target_id": "a"})
    await w.drain(timeout=1)
    assert ran == []
    paused.clear()
    await w.drain()
    assert ran == [{"target_id": "a"}]
