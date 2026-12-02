import asyncio
import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from coreassistant.auth.tokens import create_device
from coreassistant.config import Settings
from coreassistant.db.engine import make_engine
from coreassistant.db.models import Base
from coreassistant.llm.gateway import Gateway, RoleConfig
from coreassistant.llm.providers.openai_compatible import OpenAICompatibleProvider, Timeouts
from coreassistant.main_api import create_app
from tests.llm.fakes import sse, text_chunks, tool_chunks


class ScriptedLLM:
    """Fake OpenAI-compatible endpoint. Each request consumes the next scripted reply:
    ("text", "...") | ("tool", name, args) | ("slow", seconds) | ("error", status)."""

    def __init__(self):
        self.script: list[tuple] = []
        self.requests: list[dict] = []
        self.default = ("text", "ok")
        self.embed_requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/key"):
            if request.headers.get("authorization") != "Bearer sk-or-test-1234":
                return httpx.Response(401, json={"error": {"message": "bad key"}})
            return httpx.Response(200, json={"data": {"label": "test", "limit": 10,
                                                      "usage": 1.5, "limit_remaining": 8.5}})
        if request.url.path.endswith("/embeddings"):
            from tests.memory.conftest import topic_vec
            texts = json.loads(request.content)["input"]
            self.embed_requests += 1
            return httpx.Response(200, json={
                "model": "fake/embed", "usage": {"prompt_tokens": len(texts), "cost": 0},
                "data": [{"index": i, "embedding": topic_vec(t)} for i, t in enumerate(texts)]})
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "fake/model", "name": "Fake", "context_length": 1000,
                 "pricing": {"prompt": "0.000001", "completion": "0.000002"},
                 "supported_parameters": ["tools"], "created": 2}]})
        body = json.loads(request.content)
        self.requests.append(body)
        item = self.script.pop(0) if self.script else self.default
        kind = item[0]
        if kind == "text":
            return httpx.Response(200, content=sse(text_chunks(item[1], model=body["model"])))
        if kind == "tool":
            return httpx.Response(200, content=sse(tool_chunks(
                item[1], item[2], call_id=f"call_{len(self.requests)}", model=body["model"])))
        if kind == "slow":
            seconds = item[1]

            class Slow(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield sse([{"choices": [{"delta": {"content": "Начинаю…"}}]}], done=False)
                    await asyncio.sleep(seconds)
                    yield sse(text_chunks(" готово"))

            return httpx.Response(200, stream=Slow())
        if kind == "error":
            return httpx.Response(item[1], text="err")
        raise AssertionError(item)


@pytest.fixture
def llm():
    return ScriptedLLM()


PG_URL = os.environ.get("CA_TEST_DATABASE_URL")  # run the API suite against Postgres


async def _reset_schema(url: str) -> None:
    engine = make_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def settings(tmp_path):
    if PG_URL:
        asyncio.run(_reset_schema(PG_URL))
    return Settings(database_url=PG_URL or f"sqlite+aiosqlite:///{(tmp_path / 't.db').as_posix()}",
                    data_dir=tmp_path, run_max_iterations=4, run_deadline_s=30,
                    llm_roles={"chat": {"models": ["fake/model"], "timeouts": {"ttft_s": 5}}},
                    embedding_model="",  # memory tests enable embeddings explicitly
                    daily_budget_usd=10.0, run_budget_usd=1.0, _env_file=None)


@pytest.fixture
def make_client(settings, llm):
    clients = []

    def factory(**overrides):
        s = settings.model_copy(update=overrides)
        provider = OpenAICompatibleProvider("openrouter", "https://llm.test/v1", "k",
                                            transport=httpx.MockTransport(llm))
        gateway = Gateway({"openrouter": provider},
                          {"chat": RoleConfig(models=["fake/model"], timeouts=Timeouts(ttft_s=5))})
        client = TestClient(create_app(s, gateway=gateway, create_schema=True))
        client.__enter__()
        clients.append(client)
        token = client.portal.call(create_device, client.app.state.core.sessions, "test")[1]
        client.headers["Authorization"] = f"Bearer {token}"
        client.token = token
        client.llm = llm
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def wait_run(client, run_id, timeout=10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = client.get(f"/api/v1/runs/{run_id}").json()
        if run["status"] in ("succeeded", "failed", "cancelled"):
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish: {run}")


def send(client, chat_id, text, client_msg_id=None) -> dict:
    resp = client.post(f"/api/v1/chats/{chat_id}/messages",
                       json={"text": text, "client_msg_id": client_msg_id})
    assert resp.status_code == 202, resp.text
    return resp.json()
