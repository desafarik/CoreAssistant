"""Assembling streamed tool-call fragments into complete calls.

The algorithm is the one from CrewAI Hub ``_call_llm_tool_loop``: fragments are
merged per ``index``; id and name arrive once, arguments arrive in pieces.
"""

from dataclasses import dataclass, field

from coreassistant.llm.normalize import normalize_message
from coreassistant.llm.types import ToolCallPart


@dataclass
class _Slot:
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class ToolCallAccumulator:
    _slots: dict[int, _Slot] = field(default_factory=dict)

    def add(self, part: ToolCallPart) -> None:
        slot = self._slots.setdefault(part.index, _Slot())
        if part.id:
            slot.id = part.id
        if part.name:
            slot.name = part.name
        slot.arguments += part.arguments

    def calls(self) -> list[dict]:
        return [
            {
                "id": slot.id or f"call_{i}",
                "type": "function",
                "function": {"name": slot.name, "arguments": slot.arguments or "{}"},
            }
            for i, slot in sorted(self._slots.items())
            if slot.name
        ]


def finalize(content: str, tool_calls: list[dict]) -> tuple[str, list[dict]]:
    """Apply response normalization to a fully streamed message.

    Catches models that write ``<invoke>`` markup into the text instead of real tool
    calls (the donor applied this only to non-streamed responses).
    """
    norm = normalize_message({"content": content, "tool_calls": tool_calls})
    return norm["content"], norm["tool_calls"]
