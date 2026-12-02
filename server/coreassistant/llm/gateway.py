"""LLM Gateway: task roles -> models, fallback, accounting, budgets.

Callers ask for a *role* ("chat", "summarize", ...) rather than a model; the role
config lists a primary model and fallbacks (docs/ARCHITECTURE.md, D.9).

Fallback rule: the next model is tried only if the current one fails *before the
first stream event*. Once tokens have been emitted, the error goes to the caller.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from coreassistant.llm.providers.openai_compatible import OpenAICompatibleProvider, Timeouts
from coreassistant.llm.stream import ToolCallAccumulator, finalize
from coreassistant.llm.types import (
    CallContext,
    CallRecord,
    ChatResult,
    ContentDelta,
    LLMError,
    ProviderError,
    RoleNotConfigured,
    StreamDone,
    StreamEvent,
    ToolCallPart,
    Usage,
)

T = TypeVar("T", bound=BaseModel)


@dataclass(slots=True)
class RoleConfig:
    models: list[str]
    provider: str = "openrouter"
    params: dict = field(default_factory=dict)  # temperature, max_tokens, reasoning, ...
    timeouts: Timeouts = field(default_factory=Timeouts)


class UsageRecorder(Protocol):
    async def record(self, rec: CallRecord) -> None: ...


class BudgetGuard(Protocol):
    async def check(self, role: str, ctx: CallContext) -> None:
        """Raise BudgetExceeded if the call must not be made."""


class Gateway:
    def __init__(
        self,
        providers: dict[str, OpenAICompatibleProvider],
        roles: dict[str, RoleConfig],
        *,
        recorder: UsageRecorder | None = None,
        budget: BudgetGuard | None = None,
    ):
        self.providers = providers
        self.roles = roles
        self.recorder = recorder
        self.budget = budget
        self.embed_model: str | None = None  # set from config
        self.embed_provider = "openrouter"

    def role(self, name: str) -> RoleConfig:
        cfg = self.roles.get(name) or self.roles.get("chat")
        if not cfg or not cfg.models:
            raise RoleNotConfigured(f"LLM role '{name}' is not configured")
        return cfg

    async def stream(
        self,
        role: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        ctx: CallContext | None = None,
        params: dict | None = None,
    ) -> AsyncIterator[StreamEvent]:
        ctx = ctx or CallContext()
        cfg = self.role(role)
        provider = self.providers.get(cfg.provider)
        if provider is None:
            raise RoleNotConfigured(f"Provider '{cfg.provider}' for role '{role}' is not set up")
        if self.budget:
            await self.budget.check(role, ctx)

        last_error: Exception | None = None
        for model in cfg.models:
            started = time.monotonic()
            ttft_ms: int | None = None
            emitted = False
            try:
                async for event in provider.stream(
                    model, messages, tools=tools, params={**cfg.params, **(params or {})},
                    timeouts=cfg.timeouts,
                ):
                    if isinstance(event, StreamDone):
                        await self._record(CallRecord(
                            role=role, model=event.model or model, provider=provider.name,
                            ctx=ctx, usage=event.usage, latency_ms=_ms(started),
                            ttft_ms=ttft_ms, status="ok",
                        ))
                    elif ttft_ms is None:
                        ttft_ms = _ms(started)
                    emitted = emitted or not isinstance(event, StreamDone)
                    yield event
                return
            except ProviderError as e:
                await self._record(CallRecord(
                    role=role, model=model, provider=provider.name, ctx=ctx, usage=Usage(),
                    latency_ms=_ms(started), ttft_ms=ttft_ms, status="error", error=str(e),
                ))
                last_error = e
                if emitted or e.status in (401, 402, 403):
                    raise
                continue  # fallback to the next model of the role
        raise last_error or LLMError(f"No models available for role '{role}'")

    async def complete(
        self,
        role: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        ctx: CallContext | None = None,
        params: dict | None = None,
    ) -> ChatResult:
        parts: list[str] = []
        acc = ToolCallAccumulator()
        done = StreamDone()
        async for event in self.stream(role, messages, tools=tools, ctx=ctx, params=params):
            if isinstance(event, ContentDelta):
                parts.append(event.text)
            elif isinstance(event, ToolCallPart):
                acc.add(event)
            elif isinstance(event, StreamDone):
                done = event
        content, calls = finalize("".join(parts), acc.calls())
        return ChatResult(content=content, tool_calls=calls, usage=done.usage, model=done.model)

    async def complete_structured(
        self,
        role: str,
        messages: list[dict],
        schema: type[T],
        *,
        ctx: CallContext | None = None,
    ) -> T:
        """JSON-schema output validated with Pydantic; one repair retry on failure."""
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": False,
                            "schema": schema.model_json_schema()},
        }
        msgs = list(messages)
        for attempt in range(2):
            result = await self.complete(role, msgs, ctx=ctx,
                                         params={"response_format": response_format})
            text = _strip_code_fence(result.content)
            try:
                return schema.model_validate_json(text)
            except ValidationError as e:
                if attempt == 1:
                    raise LLMError(f"Structured output invalid after retry: {e}") from e
                msgs = msgs + [
                    {"role": "assistant", "content": result.content},
                    {"role": "user", "content": (
                        "Ответ не соответствует JSON-схеме. Ошибки:\n"
                        f"{json.dumps(e.errors(include_url=False), ensure_ascii=False)[:2000]}\n"
                        "Верни только исправленный JSON."
                    )},
                ]
        raise AssertionError("unreachable")

    async def embed(self, texts: list[str], *, ctx: CallContext | None = None,
                    model: str | None = None) -> tuple[list[list[float]], str]:
        """Embed texts with the configured embedding model (no cross-model fallback:
        vectors of different models are not comparable). Retries transient errors."""
        ctx = ctx or CallContext()
        model = model or self.embed_model
        if not model:
            raise RoleNotConfigured("embedding model is not configured")
        provider = self.providers[self.embed_provider]
        if self.budget:
            await self.budget.check("embed", ctx)
        last: Exception | None = None
        for attempt in range(3):
            started = time.monotonic()
            try:
                vectors, usage, served = await provider.embed(model, texts)
            except ProviderError as e:
                await self._record(CallRecord(role="embed", model=model, provider=provider.name,
                                              ctx=ctx, usage=Usage(), latency_ms=_ms(started),
                                              ttft_ms=None, status="error", error=str(e)))
                last = e
                if not e.retryable or attempt == 2:
                    raise
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            await self._record(CallRecord(role="embed", model=served, provider=provider.name,
                                          ctx=ctx, usage=usage, latency_ms=_ms(started),
                                          ttft_ms=None, status="ok"))
            return vectors, model
        raise last or LLMError("embeddings failed")

    async def _record(self, rec: CallRecord) -> None:
        if self.recorder:
            await self.recorder.record(rec)


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()
