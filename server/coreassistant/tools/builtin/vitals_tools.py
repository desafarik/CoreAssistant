"""Health tools: summaries of the user's watch/phone data, computed by code.

The model never sees raw series — only the numbers from vitals.store.analyze().
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec
from coreassistant.vitals.store import VitalsStore, summary_text


def tools(store: VitalsStore) -> list[FunctionTool]:
    async def summary(args: dict, ctx: ToolContext) -> ToolResult:
        days = int(args.get("days") or 7)
        return ToolResult(summary_text(await store.analyze(days=days),
                                       detail=str(args.get("detail") or "")))

    async def day(args: dict, ctx: ToolContext) -> ToolResult:
        raw = str(args.get("date") or "").strip().lower()
        today = datetime.now(ZoneInfo(store.tz())).date()
        try:
            d = {"": today, "сегодня": today, "today": today, "вчера": today - timedelta(1),
                 "yesterday": today - timedelta(1)}.get(raw) or date.fromisoformat(raw)
        except ValueError:
            return ToolResult("date: YYYY-MM-DD, «сегодня» или «вчера»", is_error=True)
        return ToolResult(summary_text(await store.analyze(day=d)))

    async def status(args: dict, ctx: ToolContext) -> ToolResult:
        st = await store.status()
        if not st["total"]:
            return ToolResult("Данных о здоровье пока нет: на телефоне в CoreAssistant — «Ещё → "
                              "Здоровье», разрешить доступ к Health Connect.")
        lines = [f"Последняя синхронизация: {st['last_sync']}"]
        for v in st["kinds"].values():
            lines.append(f"{v['name']}: {v['count']} записей, {(v['first'] or '')[:10]} — "
                         f"{(v['last'] or '')[:10]}")
        return ToolResult("\n".join(lines))

    return [
        FunctionTool(ToolSpec(
            id="health.summary", title="Здоровье: сводка", risk=Risk.READ,
            description="Сводка по данным часов и телефона (Samsung Health / Health Connect) за "
                        "последние N дней: пульс (покоя, во сне, максимум), признаки стресса — "
                        "в какие часы и дни недели пульс без движения выше обычного, эпизоды "
                        "высокого пульса в покое, HRV, сон по ночам и фазам, шаги, SpO2, вес, "
                        "давление, тренировки. Всё уже посчитано кодом. Ты не врач: отвечай "
                        "осторожно и советуй врача при тревожных значениях.",
            input_schema={"type": "object", "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365,
                         "description": "за сколько последних дней, по умолчанию 7"},
                "detail": {"type": "string", "enum": ["sleep", "heart", "steps"],
                           "description": "подробно по одной теме: все ночи / все дни "
                                          "периода вместо последних 7–14"}}}),
            summary),
        FunctionTool(ToolSpec(
            id="health.day", title="Здоровье: один день", risk=Risk.READ,
            description="Подробно за один день: пульс по часам, эпизоды стресса и высокого "
                        "пульса со временем, сон в ночь перед этим днём, шаги. «Что было с "
                        "пульсом вчера», «почему вчера днём такой пульс».",
            input_schema={"type": "object", "properties": {
                "date": {"type": "string", "maxLength": 12,
                         "description": "YYYY-MM-DD, «сегодня» или «вчера»"}}}), day),
        FunctionTool(ToolSpec(
            id="health.status", title="Здоровье: какие данные есть", risk=Risk.READ,
            description="Какие показатели здоровья синхронизированы, за какой период и когда "
                        "была последняя синхронизация с телефоном.",
            input_schema={"type": "object", "properties": {}}), status),
    ]
