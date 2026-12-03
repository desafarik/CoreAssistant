"""Tool specification and the runtime contract of a tool (docs/ARCHITECTURE.md, D.6)."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field, field_validator

_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


class Risk(IntEnum):
    READ = 0  # L0: reading
    DRAFT = 1  # L1: drafts, internal records
    REVERSIBLE = 2  # L2: safe reversible actions
    CONFIRM = 3  # L3: requires confirmation
    FORBIDDEN_AUTONOMOUS = 4  # L4: never autonomous


class ToolSpec(BaseModel):
    id: str  # "namespace.action", e.g. "files.read"
    title: str
    description: str  # for the LLM: short and unambiguous
    input_schema: dict = Field(default_factory=lambda: {"type": "object", "properties": {}})
    risk: Risk
    result_trust: Literal["trusted", "untrusted"] = "trusted"
    timeout_s: float = 30.0

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"tool id must look like 'namespace.action': {v!r}")
        return v

    @property
    def function_name(self) -> str:
        """OpenAI function names allow only [a-zA-Z0-9_-]: dots become '__'."""
        return self.id.replace(".", "__")

    def function_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.function_name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass(slots=True)
class ToolContext:
    run_id: str | None
    principal: str
    workspace: Path
    chat_id: str | None = None


@dataclass(slots=True)
class ToolResult:
    content: str
    is_error: bool = False
    untrusted: bool = False  # set by the hub from spec.result_trust


class Tool(Protocol):
    spec: ToolSpec

    async def invoke(self, args: dict, ctx: ToolContext) -> ToolResult: ...


class FunctionTool:
    """Wrap a plain function (sync or async) as a Tool. Sync functions run in a thread.

    ``precheck`` (optional, async): called before the user is asked to approve a call. It
    raises ValueError when the call cannot succeed (the user is not bothered), or returns
    a human-readable description shown in the approval card."""

    def __init__(self, spec: ToolSpec,
                 fn: Callable[[dict, ToolContext], str | ToolResult | Awaitable[str | ToolResult]],
                 precheck: Callable[[dict], Awaitable[str]] | None = None):
        self.spec = spec
        self._fn = fn
        self.precheck = precheck

    async def invoke(self, args: dict, ctx: ToolContext) -> ToolResult:
        if asyncio.iscoroutinefunction(self._fn):
            out = await self._fn(args, ctx)
        else:
            out = await asyncio.to_thread(self._fn, args, ctx)
        return out if isinstance(out, ToolResult) else ToolResult(str(out))
