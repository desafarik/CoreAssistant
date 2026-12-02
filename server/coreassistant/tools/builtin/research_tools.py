"""Research tools: the assistant starts a research and reads finished reports."""

import uuid

from sqlalchemy import select

from coreassistant.db.models import ResearchReport
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

STATUS_RU = {"queued": "в очереди", "running": "идёт", "done": "готово", "failed": "ошибка",
             "cancelled": "остановлено"}
REPORT_CHARS = 12_000


def tools(engine) -> list[FunctionTool]:
    sessions = engine.sessions

    def line(r: ResearchReport) -> str:
        st = STATUS_RU.get(r.status, r.status)
        if r.status == "running" and (r.progress or {}).get("message"):
            st += f": {r.progress['message']}"
        return f"{r.id} | {r.question[:150]} | {st}"

    async def start(args: dict, ctx: ToolContext) -> ToolResult:
        r = await engine.create(args["question"], args.get("depth") or "standard",
                                chat_id=uuid.UUID(ctx.chat_id) if ctx.chat_id else None,
                                origin="chat")
        return ToolResult(
            f"Исследование запущено (id {r.id}). Оно идёт в фоне несколько минут; когда "
            "будет готово, пользователь получит уведомление, а отчёт появится в разделе "
            "«Исследования» панели. Скажи пользователю об этом коротко и не жди результата.")

    async def get(args: dict, ctx: ToolContext) -> ToolResult:
        async with sessions() as s:
            if args.get("research_id"):
                try:
                    r = await s.get(ResearchReport, uuid.UUID(args["research_id"]))
                except ValueError:
                    return ToolResult("Неверный id исследования", is_error=True)
            else:
                r = await s.scalar(select(ResearchReport)
                                   .order_by(ResearchReport.created_at.desc()).limit(1))
        if r is None:
            return ToolResult("Исследование не найдено.", is_error=True)
        if r.status != "done":
            err = f" Ошибка: {r.error}" if r.error else ""
            return ToolResult(f"{line(r)}.{err}")
        text = r.report if len(r.report) <= REPORT_CHARS else r.report[:REPORT_CHARS] + "\n…"
        return ToolResult(f"Исследование «{r.question}» (id {r.id}):\n\n{text}")

    async def list_(args: dict, ctx: ToolContext) -> ToolResult:
        async with sessions() as s:
            rows = (await s.execute(select(ResearchReport)
                                    .order_by(ResearchReport.created_at.desc())
                                    .limit(20))).scalars().all()
        if not rows:
            return ToolResult("Исследований пока нет.")
        return ToolResult("Исследования (id | вопрос | статус):\n"
                          + "\n".join(line(r) for r in rows))

    return [
        FunctionTool(ToolSpec(
            id="research.start", title="Запустить исследование", risk=Risk.READ, timeout_s=30,
            description=(
                "Запустить фоновое исследование: план, поиск по многим источникам, чтение "
                "страниц, проверка цитат, отчёт со ссылками. Для сложных вопросов, сравнений, "
                "обзоров, «разберись», «исследуй». Для простого факта хватит web__search. "
                "depth: quick (~6 страниц), standard (~12), deep (~24, долго)."),
            input_schema={"type": "object", "required": ["question"], "properties": {
                "question": {"type": "string", "minLength": 3, "maxLength": 2000,
                             "description": "Вопрос полностью, с контекстом из разговора"},
                "depth": {"type": "string", "enum": ["quick", "standard", "deep"]}}}),
            start),
        FunctionTool(ToolSpec(
            id="research.get", title="Отчёт исследования", risk=Risk.READ, timeout_s=15,
            result_trust="untrusted",
            description="Статус или готовый отчёт исследования (по id; без id — последнее).",
            input_schema={"type": "object", "properties": {
                "research_id": {"type": "string"}}}),
            get),
        FunctionTool(ToolSpec(
            id="research.list", title="Список исследований", risk=Risk.READ, timeout_s=15,
            description="Последние исследования: id, вопрос, статус.",
            input_schema={"type": "object", "properties": {}}),
            list_),
    ]
