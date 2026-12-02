"""Tools for change monitors ("сообщи, когда подешевеет", "напиши, если ответят из …")."""

import uuid

from coreassistant.monitors.service import MonitorService
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec


def tools(svc: MonitorService) -> list[FunctionTool]:
    async def create(args: dict, ctx: ToolContext) -> ToolResult:
        kind = args.get("kind") or ("mail" if args.get("query") else "page")
        cfg = {k: args[k] for k in ("url", "selector", "condition", "query") if args.get(k)}
        try:
            m = await svc.create(args.get("title", ""), kind, cfg,
                                 int(args.get("interval_min") or 60), origin="chat")
        except ValueError as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)
        what = ("новые письма по запросу «" + cfg.get("query", "") + "»" if kind == "mail"
                else cfg.get("condition") or "любые изменения страницы")
        return ToolResult(f"Слежение создано (id {m.id}): «{m.title}», проверка каждые "
                          f"{m.interval_min} мин, сообщу про: {what}. Первая проверка — сейчас "
                          "(запоминаю исходное состояние). Управлять — в панели, «Слежение».")

    async def list_(args: dict, ctx: ToolContext) -> ToolResult:
        items = await svc.list_items()
        if not items:
            return ToolResult("Слежений нет.")
        return ToolResult("Слежения (id | название | что | условие | интервал | вкл | статус):\n"
                          + "\n".join(svc.line(d) for d in items))

    async def delete(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            ok = await svc.delete(uuid.UUID(args["monitor_id"]))
        except ValueError:
            ok = False
        return (ToolResult("Слежение удалено.") if ok else
                ToolResult("Не найдено — проверь id через monitors__list", is_error=True))

    return [
        FunctionTool(ToolSpec(
            id="monitors.create", title="Создать слежение", risk=Risk.REVERSIBLE,
            description="Следить за изменениями в фоне и сообщить пользователю: "
                        "kind=page — веб-страница (url; condition — условие словами, например "
                        "«цена ниже 10 000 ₽» или «появилась вакансия Python-разработчика»; без "
                        "условия — сообщу о любом изменении; selector — CSS-селектор нужного "
                        "блока, если знаешь); kind=mail — новые письма по запросу Gmail "
                        "(query, например «from:hr@company.ru» или «Челны-Холод»). "
                        "Проверяет код, модель — только при изменении.",
            input_schema={"type": "object", "required": ["kind", "title"], "properties": {
                "kind": {"type": "string", "enum": ["page", "mail"]},
                "title": {"type": "string", "maxLength": 200},
                "url": {"type": "string"}, "selector": {"type": "string"},
                "condition": {"type": "string", "maxLength": 500},
                "query": {"type": "string", "maxLength": 300},
                "interval_min": {"type": "integer", "minimum": 15, "maximum": 10080,
                                 "description": "как часто проверять, минут (по умолчанию 60)"}
            }}), create),
        FunctionTool(ToolSpec(
            id="monitors.list", title="Список слежений", risk=Risk.READ,
            description="Показать фоновые слежения и их состояние.",
            input_schema={"type": "object", "properties": {}}), list_),
        FunctionTool(ToolSpec(
            id="monitors.delete", title="Удалить слежение", risk=Risk.REVERSIBLE,
            description="Удалить слежение по id из monitors__list («хватит следить за …»).",
            input_schema={"type": "object", "required": ["monitor_id"], "properties": {
                "monitor_id": {"type": "string"}}}), delete),
    ]
