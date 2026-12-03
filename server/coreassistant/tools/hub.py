"""Tool Hub: registry and invocation.

Replaces the 30-branch if/elif dispatcher of CrewAI Hub. The hub does not decide
whether a call is *allowed* — that is the Policy (tools/policy.py).
"""

import asyncio
import json

import jsonschema

from coreassistant.tools.spec import Tool, ToolContext, ToolResult, ToolSpec

MAX_RESULT_CHARS = 30_000
_CHECKED_SCHEMAS: set[str] = set()


class ToolHub:
    def __init__(self) -> None:
        self._by_id: dict[str, Tool] = {}
        self._by_fn: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        spec = tool.spec
        if spec.id in self._by_id:
            raise ValueError(f"tool already registered: {spec.id}")
        key = json.dumps(spec.input_schema, sort_keys=True)
        if key not in _CHECKED_SCHEMAS:  # checking is slow; built-in schemas never change
            jsonschema.Draft202012Validator.check_schema(spec.input_schema)
            _CHECKED_SCHEMAS.add(key)
        self._by_id[spec.id] = tool
        self._by_fn[spec.function_name] = tool

    def unregister_prefix(self, prefix: str) -> int:
        """Remove all tools whose id starts with ``prefix`` (used when an MCP server
        reconnects or is removed)."""
        ids = [i for i in self._by_id if i.startswith(prefix)]
        for i in ids:
            tool = self._by_id.pop(i)
            self._by_fn.pop(tool.spec.function_name, None)
        return len(ids)

    def specs(self) -> list[ToolSpec]:
        return [t.spec for t in self._by_id.values()]

    def spec_by_function(self, function_name: str) -> ToolSpec | None:
        tool = self._by_fn.get(function_name)
        return tool.spec if tool else None

    def schemas(self, tool_ids: list[str]) -> list[dict]:
        return [self._by_id[i].spec.function_schema() for i in tool_ids if i in self._by_id]

    async def precheck(self, function_name: str, args: dict) -> tuple[str | None, str]:
        """Before asking the user: -> (error, description). error is set when the call
        would fail anyway (bad arguments, or the tool's own precheck refused)."""
        tool = self._by_fn.get(function_name)
        if tool is None:
            return f"неизвестный инструмент {function_name}", ""
        try:
            jsonschema.validate(args, tool.spec.input_schema)
        except jsonschema.ValidationError as e:
            return f"Ошибка аргументов: {e.message}", ""
        check = getattr(tool, "precheck", None)
        if check is None:
            return None, ""
        try:
            return None, (await asyncio.wait_for(check(args), timeout=tool.spec.timeout_s)) or ""
        except ValueError as e:
            return f"Ошибка: {e}", ""
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a broken precheck must not block approvals
            return None, f"(предпроверка не удалась: {type(e).__name__})"

    async def invoke(self, function_name: str, raw_args: str | dict,
                     ctx: ToolContext) -> ToolResult:
        tool = self._by_fn.get(function_name)
        if tool is None:
            return ToolResult(f"Ошибка: неизвестный инструмент {function_name}", is_error=True)
        spec = tool.spec
        untrusted = spec.result_trust == "untrusted"

        if isinstance(raw_args, dict):
            args = raw_args
        else:
            try:
                args = json.loads(raw_args or "{}")
            except json.JSONDecodeError as e:
                return ToolResult(f"Ошибка: аргументы не являются JSON ({e})", is_error=True)
        if not isinstance(args, dict):
            return ToolResult("Ошибка: аргументы должны быть JSON-объектом", is_error=True)
        try:
            jsonschema.validate(args, spec.input_schema)
        except jsonschema.ValidationError as e:
            return ToolResult(f"Ошибка аргументов: {e.message}", is_error=True)

        try:
            result = await asyncio.wait_for(tool.invoke(args, ctx), timeout=spec.timeout_s)
        except TimeoutError:
            return ToolResult(f"Ошибка: инструмент не ответил за {spec.timeout_s:.0f} с",
                              is_error=True, untrusted=untrusted)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # tools must never crash the run
            return ToolResult(f"Ошибка инструмента: {type(e).__name__}: {e}",
                              is_error=True, untrusted=untrusted)

        content = result.content
        if len(content) > MAX_RESULT_CHARS:
            content = content[:MAX_RESULT_CHARS] + "\n…(результат обрезан)"
        return ToolResult(content, is_error=result.is_error, untrusted=untrusted)
