"""Adapter for OpenAI-compatible chat-completions APIs (OpenRouter, later Ollama/vLLM).

Ported from CrewAI Hub ``LLM.generate_stream`` and made async, with explicit timeouts
(the donor used ``timeout=None``) and usage/cost parsing.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from coreassistant.llm.types import (
    ContentDelta,
    LLMTimeout,
    ProviderError,
    ReasoningDelta,
    StreamDone,
    StreamEvent,
    ToolCallPart,
    Usage,
)

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


@dataclass(slots=True)
class Timeouts:
    connect_s: float = 10.0
    ttft_s: float = 30.0  # until the first stream event
    idle_s: float = 60.0  # max gap between stream events
    total_s: float = 600.0


def parse_usage(raw: dict | None) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    details = raw.get("prompt_tokens_details") or {}
    cost = raw.get("cost")
    return Usage(
        prompt_tokens=int(raw.get("prompt_tokens") or 0),
        completion_tokens=int(raw.get("completion_tokens") or 0),
        cached_tokens=int(details.get("cached_tokens") or 0),
        cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
    )


def chunk_to_events(chunk: dict) -> list[StreamEvent]:
    """Convert one streamed chunk into events (content, reasoning, tool-call fragments)."""
    events: list[StreamEvent] = []
    choices = chunk.get("choices") or []
    if not choices:
        return events
    delta = choices[0].get("delta") or {}
    if not isinstance(delta, dict):
        return events

    reasoning = delta.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        events.append(ReasoningDelta(reasoning))

    content = delta.get("content")
    if isinstance(content, str) and content:
        events.append(ContentDelta(content))

    for part in delta.get("tool_calls") or []:
        if not isinstance(part, dict):
            continue
        fn = part.get("function") if isinstance(part.get("function"), dict) else {}
        args = fn.get("arguments")
        events.append(ToolCallPart(
            index=int(part.get("index", 0) or 0),
            id=part.get("id") or "",
            name=fn.get("name") or "",
            arguments=args if isinstance(args, str) else "",
        ))
    return events


class OpenAICompatibleProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str | None,
        *,
        extra_headers: dict[str, str] | None = None,
        extra_body: dict | None = None,
        timeouts: Timeouts | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        key_hint: str | None = None,
    ):
        """``key_hint``: if set, the provider requires an API key and the hint (e.g. the
        env variable name) is shown when it is missing. Local servers (Ollama) leave it None."""
        self.key_hint = key_hint
        self.name = name
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._extra_headers = extra_headers or {}
        self._extra_body = extra_body or {}
        self.timeouts = timeouts or Timeouts()
        self._transport = transport

    def set_api_key(self, key: str | None) -> None:
        self._api_key = key

    def set_extra_body(self, extra: dict | None) -> None:
        self._extra_body = extra or {}

    @property
    def has_key(self) -> bool:
        return bool(self._api_key)

    async def key_info(self) -> dict:
        """OpenRouter ``GET /key``: label, limit, usage of the current key."""
        if not self._api_key:
            raise ProviderError(f"{self.name}: API-ключ не задан", status=401)
        async with httpx.AsyncClient(timeout=15, transport=self._transport) as c:
            resp = await c.get(f"{self.base_url}/key", headers=self._headers())
        if resp.status_code >= 400:
            raise ProviderError(f"{self.name} HTTP {resp.status_code}: {resp.text[:300]}",
                                status=resp.status_code)
        return resp.json().get("data", {})

    async def embed(self, model: str, texts: list[str], *,
                    timeout_s: float = 60) -> tuple[list[list[float]], Usage, str]:
        """POST /embeddings. Returns (vectors in input order, usage, served model)."""
        if self.key_hint and not self._api_key:
            raise ProviderError(f"{self.name}: API-ключ не задан ({self.key_hint})", status=401)
        try:
            async with httpx.AsyncClient(timeout=timeout_s, transport=self._transport) as c:
                resp = await c.post(f"{self.base_url}/embeddings", headers=self._headers(),
                                    json={**self._extra_body, "model": model, "input": texts})
        except httpx.TimeoutException as e:
            raise LLMTimeout(f"{self.name}: embeddings timeout") from e
        except (httpx.TransportError, OSError) as e:
            # OSError covers ssl.SSLError raised mid-read, which httpx does not wrap.
            raise ProviderError(f"{self.name}: {type(e).__name__}: {e}", retryable=True) from e
        if resp.status_code >= 400:
            raise ProviderError(f"{self.name} HTTP {resp.status_code}: {resp.text[:300]}",
                                status=resp.status_code,
                                retryable=resp.status_code in _RETRYABLE_STATUS)
        try:
            data = resp.json()
            items = sorted(data.get("data") or [], key=lambda d: d.get("index", 0))
        except (ValueError, AttributeError) as e:
            raise ProviderError(f"{self.name}: embeddings: некорректный ответ ({e})",
                                retryable=True) from e
        if len(items) != len(texts):
            raise ProviderError(f"{self.name}: embeddings returned {len(items)} of {len(texts)}")
        return [d["embedding"] for d in items], parse_usage(data.get("usage")), \
            data.get("model") or model

    async def list_models(self) -> list[dict]:
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as c:
            resp = await c.get(f"{self.base_url}/models")
        resp.raise_for_status()
        return resp.json().get("data", [])

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self._extra_headers}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def stream(
        self,
        model: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        params: dict | None = None,
        timeouts: Timeouts | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Stream a chat completion. Raises ProviderError / LLMTimeout.

        The last event is always ``StreamDone`` (with usage if the provider sent it).
        """
        if self.key_hint and not self._api_key:
            raise ProviderError(f"{self.name}: API-ключ не задан ({self.key_hint})", status=401)
        t = timeouts or self.timeouts
        body = {**self._extra_body, **(params or {}), "model": model, "messages": messages,
                "stream": True}
        if tools:
            body["tools"] = tools
        timeout = httpx.Timeout(connect=t.connect_s, read=t.idle_s, write=30.0, pool=10.0)

        usage = Usage()
        finish_reason = None
        served_model = model
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                async with client.stream("POST", f"{self.base_url}/chat/completions",
                                         headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        text = (await resp.aread()).decode("utf-8", "replace")[:500]
                        raise ProviderError(
                            f"{self.name} HTTP {resp.status_code}: {text}",
                            status=resp.status_code,
                            retryable=resp.status_code in _RETRYABLE_STATUS,
                        )
                    lines = resp.aiter_lines()
                    first = True
                    while True:
                        wait = t.ttft_s if first else t.idle_s
                        remaining = t.total_s - (time.monotonic() - started)
                        if remaining <= 0:
                            raise LLMTimeout(f"{self.name}: total timeout {t.total_s}s")
                        try:
                            async with asyncio.timeout(min(wait, remaining)):
                                line = await anext(lines)
                        except StopAsyncIteration:
                            break
                        except TimeoutError as e:
                            phase = "first token" if first else "next chunk"
                            raise LLMTimeout(f"{self.name}: timeout waiting for {phase}") from e
                        if not line.startswith("data:"):
                            continue  # SSE comments (": OPENROUTER PROCESSING") and blanks
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(chunk.get("error"), dict):
                            err = chunk["error"]
                            code = err.get("code")
                            raise ProviderError(
                                f"{self.name} stream error: {err.get('message', err)}",
                                status=code if isinstance(code, int) else None,
                                retryable=first,
                            )
                        if chunk.get("usage"):
                            usage = parse_usage(chunk["usage"])
                        served_model = chunk.get("model") or served_model
                        choices = chunk.get("choices") or []
                        if choices and choices[0].get("finish_reason"):
                            finish_reason = choices[0]["finish_reason"]
                        for event in chunk_to_events(chunk):
                            first = False
                            yield event
        except httpx.TimeoutException as e:
            raise LLMTimeout(f"{self.name}: {type(e).__name__}") from e
        except (httpx.TransportError, OSError) as e:
            # OSError covers ssl.SSLError raised mid-read, which httpx does not wrap.
            raise ProviderError(f"{self.name}: {type(e).__name__}: {e}", retryable=True) from e

        yield StreamDone(usage=usage, model=served_model, provider=self.name,
                         finish_reason=finish_reason)
