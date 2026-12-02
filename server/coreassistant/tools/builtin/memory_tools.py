"""Memory tools for the assistant: search, remember (explicit request), forget.

remember/forget are L2: after untrusted content entered the run they need the user's
approval — otherwise a web page could plant false memories (memory poisoning).
"""

import uuid

from coreassistant.memory.store import KINDS, MemoryStore
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

_KINDS = [k for k in KINDS if k != "episode"]


def tools(store: MemoryStore) -> list[FunctionTool]:
    async def search(args: dict, ctx: ToolContext) -> ToolResult:
        hits = await store.search(args["query"], k=min(int(args.get("limit") or 8), 20))
        if not hits:
            return ToolResult("В памяти ничего не найдено.")
        lines = [f"{h.item.id} | {h.item.kind} | "
                 f"{'подтверждено' if h.item.status == 'confirmed' else 'предположение'} | "
                 f"{h.item.content}" for h in hits]
        return ToolResult("Найдено в памяти (id | тип | статус | запись):\n" + "\n".join(lines))

    async def remember(args: dict, ctx: ToolContext) -> ToolResult:
        content = args["content"].strip()
        dup = await store.search(content, k=1)
        if dup and dup[0].item.content.strip().lower() == content.lower():
            return ToolResult(f"Уже есть в памяти: {dup[0].item.id}")
        item = await store.add(kind=args.get("kind") or "fact", content=content,
                               status="confirmed", epistemic="user_stated",
                               sensitivity=args.get("sensitivity") or "normal",
                               source=("tool", ctx.run_id, args.get("quote", "")),
                               actor=f"agent:{ctx.principal}", reason="явная просьба запомнить")
        return ToolResult(f"Запомнено (id {item.id}): {item.content}")

    async def forget(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            item_id = uuid.UUID(args["memory_id"])
        except ValueError:
            return ToolResult("Неверный id записи — сначала найди её через memory__search",
                              is_error=True)
        got = await store.get(item_id)
        if got is None:
            return ToolResult("Запись не найдена", is_error=True)
        await store.update(item_id, actor=f"agent:{ctx.principal}", op="retract",
                           status="retracted", reason=args.get("reason") or "просьба забыть")
        return ToolResult(f"Забыто: {got[0].content} (запись отозвана; удалить навсегда можно "
                          "в разделе «Память»)")

    return [
        FunctionTool(ToolSpec(
            id="memory.search", title="Поиск в памяти", risk=Risk.READ,
            description="Найти в долговременной памяти сведения о пользователе, его проектах, "
                        "решениях и обязательствах. Используй, когда нужны личные данные, "
                        "которых нет в разговоре.",
            input_schema={"type": "object", "required": ["query"], "properties": {
                "query": {"type": "string", "minLength": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20}}}), search),
        FunctionTool(ToolSpec(
            id="memory.remember", title="Запомнить", risk=Risk.REVERSIBLE,
            description="Сохранить сведение в долговременную память — ТОЛЬКО когда пользователь "
                        "прямо просит запомнить. Формулируй в третьем лице: «Пользователь любит "
                        "апельсины». Обычные разговоры запоминаются автоматически.",
            input_schema={"type": "object", "required": ["content"], "properties": {
                "content": {"type": "string", "minLength": 5, "maxLength": 400},
                "kind": {"type": "string", "enum": _KINDS},
                "sensitivity": {"type": "string", "enum": ["normal", "personal", "sensitive"]},
                "quote": {"type": "string", "description": "слова пользователя"}}}), remember),
        FunctionTool(ToolSpec(
            id="memory.forget", title="Забыть", risk=Risk.REVERSIBLE,
            description="Отозвать запись памяти по id (найди её через memory__search), когда "
                        "пользователь просит забыть или говорит, что это неверно.",
            input_schema={"type": "object", "required": ["memory_id"], "properties": {
                "memory_id": {"type": "string"}, "reason": {"type": "string"}}}), forget),
    ]
