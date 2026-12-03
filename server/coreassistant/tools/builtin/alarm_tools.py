"""Alarm tools: the assistant manages the user's phone alarms (rung by the phone app)."""

from coreassistant.alarms.service import AlarmError, AlarmService, describe
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

_DAYS = {"type": "array", "maxItems": 7, "items": {"type": "integer", "minimum": 0, "maximum": 6},
         "description": "дни повтора: 0=пн … 6=вс; [0,1,2,3,4] — будни; [] — один раз"}


def tools(svc: AlarmService) -> list[FunctionTool]:
    async def guarded(fn):
        try:
            return await fn()
        except AlarmError as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)

    async def list_(args: dict, ctx: ToolContext) -> ToolResult:
        rows = await svc.list()
        if not rows:
            return ToolResult("Будильников нет.")
        now = svc.now()
        return ToolResult("Будильники на телефоне:\n" + "\n".join(describe(a, now) for a in rows))

    async def set_(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            fields = {k: v for k, v in args.items() if k != "id" and v is not None}
            if args.get("id"):
                a = await svc.find(args["id"])
                a = await svc.update(a.id, fields)
                verb = "Изменён"
            else:
                if not fields.get("time"):
                    return ToolResult("Нужно время: time «ЧЧ:ММ»", is_error=True)
                a = await svc.create(fields, origin="chat")
                verb = "Поставлен"
            return ToolResult(f"{verb}: {describe(a, svc.now())}. Телефон получит его сам.")
        return await guarded(run)

    async def delete_(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            a = await svc.find(args["id"])
            await svc.delete(a.id)
            return ToolResult(f"Удалён: {a.hour:02d}:{a.minute:02d} {a.label}".strip())
        return await guarded(run)

    async def skip_(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            a = await svc.find(args["id"])
            a = await svc.skip_next(a.id)
            return ToolResult(f"Готово: {describe(a, svc.now())}")
        return await guarded(run)

    return [
        FunctionTool(ToolSpec(
            id="alarms.list", title="Будильники: список", risk=Risk.READ,
            description="Будильники на телефоне пользователя (в приложении CoreAssistant): время, "
                        "повтор, включён ли, когда прозвенит. Вызывай перед изменением, чтобы "
                        "узнать id.",
            input_schema={"type": "object", "properties": {}}), list_),
        FunctionTool(ToolSpec(
            id="alarms.set", title="Будильники: поставить или изменить", risk=Risk.REVERSIBLE,
            description="Поставить новый будильник (без id) или изменить существующий (id из "
                        "alarms__list): время, дни повтора, дата для разового, подпись, вкл/выкл, "
                        "отложить на N минут. «Разбуди в 7:30 по будням», «выключи будильник на "
                        "8:00», «перенеси на 7:45».",
            input_schema={"type": "object", "properties": {
                "id": {"type": "string", "maxLength": 36},
                "time": {"type": "string", "pattern": r"^\d{1,2}:\d{2}$", "description": "ЧЧ:ММ"},
                "days": _DAYS,
                "date": {"type": "string", "maxLength": 10,
                         "description": "YYYY-MM-DD для разового на конкретный день"},
                "label": {"type": "string", "maxLength": 100},
                "enabled": {"type": "boolean"},
                "snooze_min": {"type": "integer", "minimum": 1, "maximum": 60}}}), set_),
        FunctionTool(ToolSpec(
            id="alarms.skip", title="Будильники: пропустить один раз", risk=Risk.REVERSIBLE,
            description="Отменить только ближайший звонок повторяющегося будильника («завтра не "
                        "буди»); разовый просто выключается.",
            input_schema={"type": "object", "required": ["id"], "properties": {
                "id": {"type": "string", "maxLength": 36}}}), skip_),
        FunctionTool(ToolSpec(
            id="alarms.delete", title="Будильники: удалить", risk=Risk.REVERSIBLE,
            description="Удалить будильник совсем (id из alarms__list).",
            input_schema={"type": "object", "required": ["id"], "properties": {
                "id": {"type": "string", "maxLength": 36}}}), delete_),
    ]
