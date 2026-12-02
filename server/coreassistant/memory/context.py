"""Memory blocks for the system prompt (docs/ARCHITECTURE.md D.5.4)."""

from coreassistant.memory.store import MemoryStore

KIND_LABEL = {"profile": "профиль", "preference": "предпочтение", "behavior": "правило",
              "fact": "факт", "project_note": "проект", "decision": "решение",
              "commitment": "обязательство", "context": "сейчас", "episode": "эпизод"}
PINNED_KINDS = ("profile", "preference", "commitment", "context")


def _line(it) -> str:
    label = KIND_LABEL.get(it.kind, it.kind)
    if it.status == "candidate":
        return f"- [{label}, предположение {round(it.confidence * 100)}%] {it.content}"
    return f"- [{label}] {it.content}"


class MemoryContext:
    def __init__(self, store: MemoryStore, *, pinned_limit: int = 40, relevant_k: int = 8,
                 max_chars: int = 3500):
        self.store = store
        self.pinned_limit = pinned_limit
        self.relevant_k = relevant_k
        self.max_chars = max_chars
        self.enabled = True

    async def build(self, query: str) -> str:
        if not self.enabled:
            return ""
        rules = await self.store.pinned(("behavior",), 20)
        pinned = await self.store.pinned(PINNED_KINDS, self.pinned_limit)
        seen = {it.id for it in rules + pinned}
        relevant = [h.item for h in await self.store.search(query, k=self.relevant_k,
                                                            exclude=seen)] if query else []
        parts = []
        if rules:
            parts.append("## Правила, которые задал пользователь\n"
                         + "\n".join(f"- {it.content}" for it in rules))
        if pinned:
            parts.append("## Что ты знаешь о пользователе (долговременная память)\n"
                         + "\n".join(_line(it) for it in pinned))
        if relevant:
            parts.append("## Из памяти, возможно относится к запросу\n"
                         + "\n".join(_line(it) for it in relevant))
        if not parts:
            return ""
        await self.store.touch([it.id for it in pinned + relevant])
        text = ("\n\n".join(parts) + "\n\nПользуйся этим, когда уместно. Пометка «предположение» "
                "— не выдавай за факт; если важно, уточни у пользователя.")
        return text[: self.max_chars]
