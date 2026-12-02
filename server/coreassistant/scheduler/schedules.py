"""Schedule specs and next-run computation (all in the user's timezone).

spec:
  {"type": "once", "at": "2026-12-05T09:00"}             local time
  {"type": "interval", "minutes": 60}
  {"type": "daily", "time": "08:30"}
  {"type": "weekly", "days": [0, 2, 4], "time": "19:00"}  0 = Monday
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


class ScheduleError(ValueError):
    pass


def _hm(value: str) -> tuple[int, int]:
    try:
        h, m = (int(x) for x in str(value).split(":"))
    except ValueError as e:
        raise ScheduleError(f"время в формате ЧЧ:ММ, получено «{value}»") from e
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ScheduleError(f"неверное время: {value}")
    return h, m


def parse_local(value: str, tz: str) -> datetime:
    """ISO datetime; naive values are in the user's timezone."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as e:
        raise ScheduleError(f"неверная дата/время: {value}") from e
    return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(tz))


def validate(spec: dict, tz: str) -> dict:
    t = spec.get("type")
    if t == "once":
        parse_local(spec.get("at", ""), tz)
    elif t == "interval":
        m = spec.get("minutes")
        if not isinstance(m, int) or not 5 <= m <= 60 * 24 * 31:
            raise ScheduleError("интервал — целое число минут от 5")
    elif t == "daily":
        _hm(spec.get("time", ""))
    elif t == "weekly":
        days = spec.get("days")
        if not days or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
            raise ScheduleError("дни недели — числа 0–6 (0 = понедельник)")
        _hm(spec.get("time", ""))
    else:
        raise ScheduleError(f"неизвестный тип расписания: {t}")
    return spec


def next_run(spec: dict, after: datetime, tz: str) -> datetime | None:
    """First firing strictly after ``after`` (UTC-aware), or None if it never fires again."""
    zone = ZoneInfo(tz)
    t = spec["type"]
    if t == "once":
        at = parse_local(spec["at"], tz).astimezone(UTC)
        return at if at > after else None
    if t == "interval":
        return after + timedelta(minutes=spec["minutes"])
    h, m = _hm(spec["time"])
    local = after.astimezone(zone)
    days = range(0, 8)
    for d in days:
        day = (local + timedelta(days=d)).date()
        cand = datetime(day.year, day.month, day.day, h, m, tzinfo=zone)
        if cand.astimezone(UTC) <= after:
            continue
        if t == "weekly" and cand.weekday() not in spec["days"]:
            continue
        return cand.astimezone(UTC)
    return None


def describe(spec: dict, tz: str) -> str:
    t = spec.get("type")
    if t == "once":
        return f"один раз, {parse_local(spec['at'], tz).astimezone(ZoneInfo(tz)):%d.%m.%Y %H:%M}"
    if t == "interval":
        m = spec["minutes"]
        return f"каждые {m // 60} ч" if m % 60 == 0 else f"каждые {m} мин"
    if t == "daily":
        return f"ежедневно в {spec['time']}"
    if t == "weekly":
        return f"{', '.join(WEEKDAYS[d] for d in sorted(spec['days']))} в {spec['time']}"
    return str(spec)
