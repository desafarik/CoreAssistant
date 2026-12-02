"""Task and automation tools for the assistant. Times are the user's local time."""

import uuid
from zoneinfo import ZoneInfo

from coreassistant.scheduler.schedules import ScheduleError, describe, parse_local
from coreassistant.tasks.service import TaskService, aware
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

_TIME = {"type": "string", "description": "Местное время пользователя, ISO: "
                                          "2026-12-05T18:00 (или дата 2026-12-05)"}
STATUS_RU = {"planned": "запланирована", "in_progress": "в работе", "waiting": "ждёт",
             "done": "сделана", "cancelled": "отменена"}


def tools(svc: TaskService, automations) -> list[FunctionTool]:
    tz = svc.tz

    def when(value: str | None, *, end_of_day: bool = False):
        if not value:
            return None
        v = value.strip()
        if len(v) == 10:  # date only
            v += "T23:59" if end_of_day else "T09:00"
        return parse_local(v, tz())

    def fmt(t) -> str:
        z = ZoneInfo(tz())
        parts = [f"{t.id} | {t.title} | {STATUS_RU.get(t.status, t.status)}"]
        if t.due_at:
            parts.append(f"срок {aware(t.due_at).astimezone(z):%d.%m.%Y %H:%M}")
        if t.remind_at and t.status in ("planned", "in_progress", "waiting"):
            parts.append(f"напомнить {aware(t.remind_at).astimezone(z):%d.%m.%Y %H:%M}")
        return " | ".join(parts)

    async def create(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            due, remind = when(args.get("due"), end_of_day=True), when(args.get("remind_at"))
        except ScheduleError as e:
            return ToolResult(f"Ошибка даты: {e}", is_error=True)
        dup = await svc.find_similar_open(args["title"], 0.8)
        if dup:
            return ToolResult(f"Похожая открытая задача уже есть: {fmt(dup)}. Обнови её через "
                              "tasks__update, если нужно.")
        t = await svc.create(args["title"], notes=args.get("notes", ""), due_at=due,
                             remind_at=remind, project=args.get("project"),
                             priority=int(args.get("priority") or 2), origin="chat",
                             chat_id=uuid.UUID(ctx.chat_id) if ctx.chat_id else None)
        return ToolResult(f"Задача создана: {fmt(t)}")

    async def list_(args: dict, ctx: ToolContext) -> ToolResult:
        items = await svc.list_items(status=args.get("status") or "open")
        if not items:
            return ToolResult("Задач нет.")
        return ToolResult("Задачи (id | название | статус | срок):\n"
                          + "\n".join(fmt(t) for t in items[:100]))

    async def update(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            task_id = uuid.UUID(args["task_id"])
            fields = {k: args[k] for k in ("title", "notes", "status", "project", "priority")
                      if k in args}
            if "due" in args:
                fields["due_at"] = when(args["due"], end_of_day=True)
            if "remind_at" in args:
                fields["remind_at"] = when(args["remind_at"])
            t = await svc.update(task_id, **fields)
        except (ValueError, ScheduleError) as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)
        except LookupError:
            return ToolResult("Задача не найдена — проверь id через tasks__list", is_error=True)
        return ToolResult(f"Обновлено: {fmt(t)}")

    async def auto_create(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            a = await automations.create(args["title"], args["instruction"], args["schedule"],
                                         args.get("notify") or "always")
        except (ValueError, ScheduleError) as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)
        return ToolResult(f"Автоматизация создана: {a.title} ({describe(a.schedule, tz())}). "
                          "Управлять — в панели, раздел «Автоматизации».")

    async def auto_list(args: dict, ctx: ToolContext) -> ToolResult:
        items = await automations.list_items()
        if not items:
            return ToolResult("Автоматизаций нет.")
        return ToolResult("\n".join(f"{a['id']} | {a['title']} | {a['schedule_text']} | "
                                    f"{'вкл' if a['enabled'] else 'выкл'}" for a in items))

    sched_schema = {"type": "object", "required": ["type"], "properties": {
        "type": {"type": "string", "enum": ["once", "interval", "daily", "weekly"]},
        "at": {"type": "string", "description": "для once: местное время ISO"},
        "minutes": {"type": "integer", "minimum": 5},
        "time": {"type": "string", "description": "для daily/weekly: ЧЧ:ММ"},
        "days": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 6},
                 "description": "для weekly: 0 — понедельник … 6 — воскресенье"}}}
    return [
        FunctionTool(ToolSpec(
            id="tasks.create", title="Создать задачу", risk=Risk.DRAFT,
            description="Записать задачу или напоминание, когда пользователь просит "
                        "(«запиши», «напомни», «надо сделать до …»). remind_at — когда "
                        "прислать напоминание; due — срок.",
            input_schema={"type": "object", "required": ["title"], "properties": {
                "title": {"type": "string", "minLength": 2, "maxLength": 300},
                "notes": {"type": "string"}, "due": _TIME, "remind_at": _TIME,
                "project": {"type": "string"},
                "priority": {"type": "integer", "minimum": 1, "maximum": 3}}}), create),
        FunctionTool(ToolSpec(
            id="tasks.list", title="Список задач", risk=Risk.READ,
            description="Показать задачи пользователя (по умолчанию открытые).",
            input_schema={"type": "object", "properties": {"status": {
                "type": "string", "enum": ["open", "done", "cancelled", "all"]}}}), list_),
        FunctionTool(ToolSpec(
            id="tasks.update", title="Изменить задачу", risk=Risk.DRAFT,
            description="Изменить задачу по id: отметить сделанной (status=done), перенести "
                        "срок, напоминание, название.",
            input_schema={"type": "object", "required": ["task_id"], "properties": {
                "task_id": {"type": "string"}, "title": {"type": "string"},
                "notes": {"type": "string"}, "due": _TIME, "remind_at": _TIME,
                "status": {"type": "string", "enum": list(STATUS_RU)},
                "project": {"type": "string"},
                "priority": {"type": "integer", "minimum": 1, "maximum": 3}}}), update),
        FunctionTool(ToolSpec(
            id="automations.create", title="Создать автоматизацию", risk=Risk.REVERSIBLE,
            description="Регулярно выполнять поручение в фоне («каждое утро проверяй …», «раз "
                        "в час следи за …»). instruction — что сделать и что прислать.",
            input_schema={"type": "object", "required": ["title", "instruction", "schedule"],
                          "properties": {
                              "title": {"type": "string", "maxLength": 200},
                              "instruction": {"type": "string", "minLength": 10},
                              "schedule": sched_schema,
                              "notify": {"type": "string",
                                         "enum": ["always", "on_change", "never"]}}}),
            auto_create),
        FunctionTool(ToolSpec(
            id="automations.list", title="Список автоматизаций", risk=Risk.READ,
            description="Показать фоновые автоматизации.",
            input_schema={"type": "object", "properties": {}}), auto_list),
    ]
