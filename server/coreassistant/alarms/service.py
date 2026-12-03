"""Phone alarms: stored on the server (so the assistant can manage them), rung by the phone.

Every change emits an ``alarms_changed`` event on the session WebSocket; the phone app then
re-reads the list and reschedules AlarmManager. Times are local wall-clock (the server's
timezone setting); the phone schedules in its own zone, which is the same in practice.
"""

import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Alarm, utcnow

SYSTEM_RUN = uuid.UUID(int=0)  # run_id of non-run events (same as notify.service)
DAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MAX_ALARMS = 60


class AlarmError(ValueError):
    pass


def next_fire(a: Alarm, now: datetime) -> datetime | None:
    """Next ring time (aware, in now's zone) or None (off / one-off in the past)."""
    if not a.enabled:
        return None
    zone = now.tzinfo
    days = sorted(set(a.days or []))
    if not days:
        if a.date:
            d = date.fromisoformat(a.date)
            t = datetime(d.year, d.month, d.day, a.hour, a.minute, tzinfo=zone)
            return t if t > now else None
        t = now.replace(hour=a.hour, minute=a.minute, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    skip = date.fromisoformat(a.skip_until) if a.skip_until else None
    for i in range(0, 15):
        d = now.date() + timedelta(days=i)
        if d.weekday() not in days or (skip and d <= skip):
            continue
        t = datetime(d.year, d.month, d.day, a.hour, a.minute, tzinfo=zone)
        if t > now:
            return t
    return None


def describe(a: Alarm, now: datetime) -> str:
    when = f"{a.hour:02d}:{a.minute:02d}"
    days = sorted(set(a.days or []))
    if days == list(range(7)):
        rep = "каждый день"
    elif days == [0, 1, 2, 3, 4]:
        rep = "по будням"
    elif days == [5, 6]:
        rep = "по выходным"
    elif days:
        rep = ", ".join(DAYS_RU[d] for d in days)
    elif a.date:
        rep = f"один раз {a.date}"
    else:
        rep = "один раз"
    nxt = next_fire(a, now)
    state = "выключен" if not a.enabled else (
        f"следующий {nxt.strftime('%d.%m %H:%M')}" if nxt else "уже прошёл")
    skip = f", пропуск до {a.skip_until}" if a.skip_until and days else ""
    label = f" «{a.label}»" if a.label else ""
    return f"{when}{label} — {rep}, {state}{skip} [id {str(a.id)[:8]}]"


class AlarmService:
    def __init__(self, sessions: async_sessionmaker, tz: Callable[[], str], run_store):
        self.sessions = sessions
        self.tz = tz
        self.run_store = run_store

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.tz()))

    def out(self, a: Alarm) -> dict:
        nxt = next_fire(a, self.now())
        return {"id": str(a.id), "hour": a.hour, "minute": a.minute, "days": a.days or [],
                "date": a.date, "label": a.label, "enabled": a.enabled,
                "skip_until": a.skip_until, "snooze_min": a.snooze_min, "vibrate": a.vibrate,
                "origin": a.origin, "next_at": nxt.isoformat() if nxt else None,
                "text": describe(a, self.now()),
                "updated_at": a.updated_at.isoformat() if a.updated_at else None}

    async def _changed(self) -> None:
        await self.run_store.append_event(SYSTEM_RUN, None, "alarms_changed", {})

    async def list(self) -> list[Alarm]:
        async with self.sessions() as s:
            rows = (await s.execute(select(Alarm))).scalars().all()
        return sorted(rows, key=lambda a: (a.hour, a.minute))

    async def find(self, ref: str) -> Alarm:
        """By full id or its first 8 characters (as the assistant sees it)."""
        ref = ref.strip().lower()
        for a in await self.list():
            if str(a.id) == ref or (len(ref) >= 6 and str(a.id).startswith(ref)):
                return a
        raise AlarmError(f"будильник {ref} не найден")

    @staticmethod
    def _apply(a: Alarm, fields: dict) -> None:
        if fields.get("time"):
            try:
                h, m = str(fields["time"]).strip().split(":")
                fields["hour"], fields["minute"] = int(h), int(m)
            except ValueError as e:
                raise AlarmError("time: ЧЧ:ММ") from e
        if "hour" in fields:
            a.hour = int(fields["hour"])
        if "minute" in fields:
            a.minute = int(fields["minute"])
        if not (0 <= (a.hour or 0) <= 23 and 0 <= (a.minute or 0) <= 59):
            raise AlarmError("время вне диапазона 00:00–23:59")
        if "days" in fields:
            days = sorted({int(d) for d in fields["days"] or []})
            if any(d < 0 or d > 6 for d in days):
                raise AlarmError("days: 0=пн … 6=вс")
            a.days = days
            if days:
                a.date = None
        if "date" in fields:
            if fields["date"]:
                try:
                    date.fromisoformat(str(fields["date"]))
                except ValueError as e:
                    raise AlarmError("date: YYYY-MM-DD") from e
                a.date, a.days = str(fields["date"]), []
            else:
                a.date = None
        if "label" in fields:
            a.label = str(fields["label"] or "")[:100]
        for k in ("enabled", "vibrate"):
            if fields.get(k) is not None:
                setattr(a, k, bool(fields[k]))
        if fields.get("snooze_min"):
            a.snooze_min = max(1, min(int(fields["snooze_min"]), 60))
        if "skip_until" in fields:
            a.skip_until = str(fields["skip_until"]) if fields["skip_until"] else None

    async def create(self, fields: dict, origin: str = "phone") -> Alarm:
        if len(await self.list()) >= MAX_ALARMS:
            raise AlarmError(f"не больше {MAX_ALARMS} будильников")
        a = Alarm(hour=0, minute=0, days=[], label="", enabled=True, snooze_min=10,
                  vibrate=True, origin=origin)
        self._apply(a, dict(fields))
        async with self.sessions.begin() as s:
            s.add(a)
        await self._changed()
        return a

    async def update(self, alarm_id: uuid.UUID, fields: dict) -> Alarm:
        async with self.sessions.begin() as s:
            a = await s.get(Alarm, alarm_id)
            if a is None:
                raise AlarmError("будильник не найден")
            self._apply(a, dict(fields))
            a.updated_at = utcnow()
        await self._changed()
        return a

    async def delete(self, alarm_id: uuid.UUID) -> bool:
        async with self.sessions.begin() as s:
            res = await s.execute(delete(Alarm).where(Alarm.id == alarm_id))
        await self._changed()
        return bool(res.rowcount)

    async def skip_next(self, alarm_id: uuid.UUID) -> Alarm:
        """Repeating: skip the next ring only. One-off: turn it off."""
        async with self.sessions() as s:
            a = await s.get(Alarm, alarm_id)
        if a is None:
            raise AlarmError("будильник не найден")
        nxt = next_fire(a, self.now())
        if not a.days or nxt is None:
            return await self.update(alarm_id, {"enabled": False})
        return await self.update(alarm_id, {"skip_until": nxt.date().isoformat()})

    async def fired(self, alarm_id: uuid.UUID) -> None:
        """The phone rang it: a one-off is done."""
        async with self.sessions() as s:
            a = await s.get(Alarm, alarm_id)
        if a is not None and not a.days and a.enabled:
            await self.update(alarm_id, {"enabled": False})
