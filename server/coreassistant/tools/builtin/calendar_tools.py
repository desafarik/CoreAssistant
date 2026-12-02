"""Google Calendar tools. Times are the user's local time (ISO, no offset needed).

Event texts can come from other people (invitations), so results are untrusted: after
reading the calendar, changes ask for confirmation (taint), like after reading the web.
"""

from datetime import date, datetime, timedelta

from coreassistant.integrations.google import Calendar, GoogleError, GoogleNotConnected
from coreassistant.scheduler.schedules import ScheduleError, parse_local
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

_TIME = {"type": "string", "description": "Местное время ISO: 2026-12-05T18:00, "
                                          "для события на весь день — дата 2026-12-05"}


def tools(cal: Calendar) -> list[FunctionTool]:
    def tz() -> str:
        return cal.account.tz()

    def moment(value: str) -> datetime | date:
        v = str(value).strip()
        if len(v) == 10:
            return date.fromisoformat(v)
        return parse_local(v, tz())

    def as_dt(v: datetime | date, end_of_day: bool = False) -> datetime:
        if isinstance(v, datetime):
            return v
        t = datetime(v.year, v.month, v.day, tzinfo=cal.zone())
        return t + timedelta(days=1) if end_of_day else t

    async def guarded(fn):
        try:
            return await fn()
        except GoogleNotConnected as e:
            return ToolResult(f"{e}. Скажи пользователю, что календарь не подключён.",
                              is_error=True)
        except (ValueError, ScheduleError) as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)
        except GoogleError as e:
            return ToolResult(str(e), is_error=True)

    async def events(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            now = datetime.now(cal.zone())
            start = (as_dt(moment(args["from"])) if args.get("from")
                     else now.replace(hour=0, minute=0, second=0, microsecond=0))
            end = (as_dt(moment(args["to"]), end_of_day=True) if args.get("to")
                   else start + timedelta(days=7))
            if end <= start:
                raise ValueError("«to» раньше «from»")
            items = await cal.events(start, end, args.get("query"), int(args.get("limit") or 50))
            head = f"События {start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M} ({tz()})"
            if not items:
                return ToolResult(f"{head}: нет событий.")
            return ToolResult(head + " (id | когда | название | …):\n"
                              + "\n".join(cal.line(e) for e in items))
        return await guarded(run)

    async def create(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            start = moment(args["start"])
            all_day = bool(args.get("all_day")) or not isinstance(start, datetime)
            end = moment(args["end"]) if args.get("end") else None
            if end is None and not all_day and args.get("duration_min"):
                end = start + timedelta(minutes=int(args["duration_min"]))
            e = await cal.create(args["title"], start, end, all_day=all_day,
                                 location=args.get("location", ""),
                                 description=args.get("description", ""),
                                 reminder_min=args.get("reminder_min"))
            return ToolResult(f"Событие создано: {cal.line(e)}")
        return await guarded(run)

    async def update(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            fields = {k: args.get(k) for k in ("title", "location", "description",
                                               "reminder_min")}
            if args.get("start"):
                start = moment(args["start"])
                fields["start"] = start
                fields["all_day"] = bool(args.get("all_day")) or not isinstance(start, datetime)
                if args.get("end"):
                    fields["end"] = moment(args["end"])
                elif args.get("duration_min") and isinstance(start, datetime):
                    fields["end"] = start + timedelta(minutes=int(args["duration_min"]))
                elif isinstance(start, datetime):  # keep the old duration
                    old = await cal.get(args["event_id"])
                    s, en = old.get("start", {}), old.get("end", {})
                    if s.get("dateTime") and en.get("dateTime"):
                        fields["end"] = start + (datetime.fromisoformat(en["dateTime"])
                                                 - datetime.fromisoformat(s["dateTime"]))
            elif args.get("end"):
                raise ValueError("чтобы изменить время, передайте start")
            e = await cal.update(args["event_id"], **fields)
            return ToolResult(f"Событие изменено: {cal.line(e)}")
        return await guarded(run)

    async def delete(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            e = await cal.get(args["event_id"])
            await cal.delete(args["event_id"])
            return ToolResult(f"Событие удалено: {cal.line(e)}")
        return await guarded(run)

    edit_props = {"title": {"type": "string", "maxLength": 300}, "start": _TIME, "end": _TIME,
                  "duration_min": {"type": "integer", "minimum": 5, "maximum": 1440},
                  "all_day": {"type": "boolean"},
                  "location": {"type": "string", "maxLength": 300},
                  "description": {"type": "string", "maxLength": 4000},
                  "reminder_min": {"type": "integer", "minimum": 0, "maximum": 40320,
                                   "description": "за сколько минут напомнить (уведомление "
                                                  "Google на телефоне)"}}
    return [
        FunctionTool(ToolSpec(
            id="calendar.events", title="Календарь: события", risk=Risk.READ,
            result_trust="untrusted",
            description="Посмотреть события Google Календаря пользователя за период (по "
                        "умолчанию — с начала сегодняшнего дня на 7 дней). «Что у меня завтра», "
                        "«когда я свободен», проверка пересечений перед записью.",
            input_schema={"type": "object", "properties": {
                "from": _TIME, "to": _TIME,
                "query": {"type": "string", "description": "поиск по тексту событий"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 250}}}), events),
        FunctionTool(ToolSpec(
            id="calendar.create", title="Календарь: создать событие", risk=Risk.REVERSIBLE,
            description="Добавить событие в Google Календарь пользователя («запиши меня к врачу "
                        "в четверг в 15:00»). Без end — 1 час (или duration_min). Только для "
                        "самого пользователя: приглашать других нельзя.",
            input_schema={"type": "object", "required": ["title", "start"],
                          "properties": edit_props}), create),
        FunctionTool(ToolSpec(
            id="calendar.update", title="Календарь: изменить событие", risk=Risk.REVERSIBLE,
            description="Перенести или изменить событие по id из calendar__events. При переносе "
                        "без end длительность сохраняется.",
            input_schema={"type": "object", "required": ["event_id"], "properties": {
                "event_id": {"type": "string"}, **edit_props}}), update),
        FunctionTool(ToolSpec(
            id="calendar.delete", title="Календарь: удалить событие", risk=Risk.CONFIRM,
            description="Удалить событие по id из calendar__events (с подтверждением "
                        "пользователя).",
            input_schema={"type": "object", "required": ["event_id"], "properties": {
                "event_id": {"type": "string"}}}), delete),
    ]
