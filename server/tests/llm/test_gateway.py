import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from coreassistant.llm.gateway import Gateway, RoleConfig
from coreassistant.llm.providers.openai_compatible import OpenAICompatibleProvider, Timeouts
from coreassistant.llm.types import (
    BudgetExceeded,
    CallContext,
    ContentDelta,
    LLMTimeout,
    ProviderError,
    StreamDone,
)
from tests.llm.fakes import sse, text_chunks, tool_chunks


class Recorder:
    def __init__(self):
        self.records = []

    async def record(self, rec):
        self.records.append(rec)


def make_gateway(handler, models=("a", "b"), recorder=None, budget=None, timeouts=None):
    provider = OpenAICompatibleProvider(
        "openrouter", "https://llm.test/v1", "key", transport=httpx.MockTransport(handler))
    roles = {"chat": RoleConfig(models=list(models), timeouts=timeouts or Timeouts())}
    return Gateway({"openrouter": provider}, roles, recorder=recorder, budget=budget)


async def test_stream_text_and_usage_recorded():
    rec = Recorder()

    def handler(request):
        body = json.loads(request.content)
        assert body["stream"] is True
        assert request.headers["authorization"] == "Bearer key"
        return httpx.Response(200, content=sse(text_chunks("Привет", model=body["model"])))

    gw = make_gateway(handler, recorder=rec)
    events = [e async for e in gw.stream("chat", [{"role": "user", "content": "hi"}])]
    assert "".join(e.text for e in events if isinstance(e, ContentDelta)) == "Привет"
    done = events[-1]
    assert isinstance(done, StreamDone) and done.usage.cost_usd == 0.001
    assert [r.status for r in rec.records] == ["ok"]
    assert rec.records[0].model == "a" and rec.records[0].usage.completion_tokens == 6


async def test_fallback_before_first_token():
    rec = Recorder()

    def handler(request):
        model = json.loads(request.content)["model"]
        if model == "a":
            return httpx.Response(503, text="overloaded")
        return httpx.Response(200, content=sse(text_chunks("ok", model=model)))

    gw = make_gateway(handler, recorder=rec)
    result = await gw.complete("chat", [{"role": "user", "content": "hi"}])
    assert result.content == "ok" and result.model == "b"
    assert [(r.model, r.status) for r in rec.records] == [("a", "error"), ("b", "ok")]


async def test_no_fallback_on_auth_error():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(401, text="bad key")

    gw = make_gateway(handler)
    with pytest.raises(ProviderError) as ei:
        await gw.complete("chat", [{"role": "user", "content": "hi"}])
    assert ei.value.status == 401 and calls == ["a"]


async def test_raw_ssl_error_mid_stream_falls_back():
    import ssl

    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise ssl.SSLError("DECRYPTION_FAILED_OR_BAD_RECORD_MAC")
            yield b""

    def handler(request):
        model = json.loads(request.content)["model"]
        if model == "a":
            return httpx.Response(200, stream=BrokenStream())
        return httpx.Response(200, content=sse(text_chunks("ok", model=model)))

    gw = make_gateway(handler)
    assert (await gw.complete("chat", [{"role": "user", "content": "x"}])).content == "ok"


async def test_embed_retries_raw_ssl_error():
    import ssl
    attempts = []

    def handler(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise ssl.SSLError("DECRYPTION_FAILED_OR_BAD_RECORD_MAC")
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0, 0.0]}
                                                  for i, _ in enumerate(texts)]})

    gw = make_gateway(handler)
    gw.embed_model = "e"
    vectors, model = await gw.embed(["а", "б"])
    assert vectors == [[1.0, 0.0], [1.0, 0.0]] and len(attempts) == 2


async def test_missing_key_fails_fast_without_request():
    calls = []
    provider = OpenAICompatibleProvider(
        "openrouter", "https://llm.test/v1", None, key_hint="CA_OPENROUTER_API_KEY",
        transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)))
    gw = Gateway({"openrouter": provider}, {"chat": RoleConfig(models=["a", "b"])})
    with pytest.raises(ProviderError) as ei:
        await gw.complete("chat", [{"role": "user", "content": "hi"}])
    assert "CA_OPENROUTER_API_KEY" in str(ei.value) and calls == []


async def test_tool_call_fragments_are_assembled():
    def handler(request):
        return httpx.Response(200, content=sse(tool_chunks("files__read", {"path": "Заметки.md"})))

    gw = make_gateway(handler)
    result = await gw.complete("chat", [{"role": "user", "content": "x"}],
                               tools=[{"type": "function"}])
    assert result.tool_calls == [{
        "id": "c1", "type": "function",
        "function": {"name": "files__read", "arguments": '{"path": "Заметки.md"}'},
    }]


async def test_ttft_timeout_then_fallback():
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(5)
            yield b""

    def handler(request):
        model = json.loads(request.content)["model"]
        if model == "a":
            return httpx.Response(200, stream=SlowStream())
        return httpx.Response(200, content=sse(text_chunks("fast", model=model)))

    gw = make_gateway(handler, timeouts=Timeouts(ttft_s=0.2))
    result = await gw.complete("chat", [{"role": "user", "content": "hi"}])
    assert result.content == "fast"


async def test_ttft_timeout_single_model_raises():
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(5)
            yield b""

    gw = make_gateway(lambda r: httpx.Response(200, stream=SlowStream()), models=("a",),
                      timeouts=Timeouts(ttft_s=0.2))
    with pytest.raises(LLMTimeout):
        await gw.complete("chat", [{"role": "user", "content": "hi"}])


async def test_budget_guard_blocks_call():
    called = []

    class Budget:
        async def check(self, role, ctx):
            raise BudgetExceeded("daily limit")

    gw = make_gateway(lambda r: called.append(1) or httpx.Response(500), budget=Budget())
    with pytest.raises(BudgetExceeded):
        await gw.complete("chat", [{"role": "user", "content": "hi"}], ctx=CallContext(run_id="r"))
    assert called == []


async def test_structured_output_with_repair():
    class Answer(BaseModel):
        city: str
        days: int

    replies = iter(['{"city": "Казань"}', '```json\n{"city": "Казань", "days": 2}\n```'])

    def handler(request):
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_schema"
        return httpx.Response(200, content=sse(text_chunks(next(replies), model=body["model"])))

    gw = make_gateway(handler)
    out = await gw.complete_structured("chat", [{"role": "user", "content": "x"}], Answer)
    assert out == Answer(city="Казань", days=2)
