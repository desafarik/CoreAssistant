import json
import uuid

import httpx
import pytest

from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base
from coreassistant.notify.telegram import TelegramBot

TOKEN = "123456:ABCdefGhIJKlmNoPQRstuVWXyz0123456789"


class FakeSecrets:
    def __init__(self):
        self.data = {}

    async def get(self, name):
        return self.data.get(name)

    async def set(self, name, value):
        self.data[name] = value

    async def delete(self, name):
        self.data.pop(name, None)


class BotAPI:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.valid = {TOKEN}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token, method = request.url.path.split("/bot", 1)[1].split("/")
        params = json.loads(request.content or b"{}")
        if token not in self.valid:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        self.calls.append((method, params))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "ca_test_bot"}})
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": []})
        if method == "sendMessage":
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.calls)}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


class FakeApprovals:
    def __init__(self):
        self.decided = []

    async def decide(self, aid, *, approve, by, comment):
        self.decided.append((aid, approve))

        class Row:
            status = "approved" if approve else "rejected"
            tool_id, risk, run_id = "files.delete", 3, uuid.uuid4()
        return Row()


@pytest.fixture
async def bot(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'tg.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    api = BotAPI()
    b = TelegramBot(make_sessionmaker(engine), FakeSecrets(), transport=httpx.MockTransport(api))
    b.api = api
    yield b
    await b.stop()
    await engine.dispose()


def msg(chat_id, text, username="ivan"):
    return {"message": {"chat": {"id": chat_id}, "from": {"username": username}, "text": text}}


async def test_token_link_and_deliver(bot):
    with pytest.raises(RuntimeError):
        await bot.set_token("999:wrong-token-wrong-token-xx")
    assert bot.token is None and bot.secrets.data == {}
    st = await bot.set_token(TOKEN)
    assert st["configured"] and st["bot"] == "ca_test_bot" and not st["linked"]
    assert bot.secrets.data  # stored encrypted by the real secrets store

    # wrong code -> instructions, not linked
    await bot.handle(msg(42, "/start 000000"))
    assert not bot.status()["linked"] and "код" in bot.api.sent()[-1]["text"]
    code = bot.new_code()
    await bot.handle(msg(42, f"/start {code}"))
    st = bot.status()
    assert st["linked"] and st["linked_user"] == "ivan"
    assert bot.code is None  # one-time

    # a stranger cannot take over or talk to the assistant
    before = len(bot.api.calls)
    await bot.handle(msg(7, f"/start {code}"))
    await bot.handle(msg(7, "привет"))
    assert bot.link["chat_id"] == 42
    assert all(p.get("chat_id") != 7 or "код" in p.get("text", "")
               for m, p in bot.api.calls[before:])

    class N:
        title, body = "Напоминание: тест", "x" * 5000
    r = await bot.deliver(N(), [{"text": "✅", "data": "ap:1:y"}])
    assert r == {"ok": True}
    parts = bot.api.sent()[-2:]
    assert len(parts) == 2 and "reply_markup" in parts[1] and "reply_markup" not in parts[0]

    await bot.unlink()
    assert (await bot.deliver(N(), []))["ok"] is False


async def test_callbacks_and_stop(bot):
    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    bot.approvals = FakeApprovals()
    stopped = []

    async def on_stop():
        stopped.append(True)
    bot.on_stop = on_stop
    aid = uuid.uuid4()
    cq = {"id": "cb1", "data": f"ap:{aid}:y", "message": {"message_id": 5, "chat": {"id": 42}}}
    await bot.handle({"callback_query": cq})
    assert bot.approvals.decided == [(aid, True)]
    methods = [m for m, _ in bot.api.calls]
    assert "answerCallbackQuery" in methods and "editMessageReplyMarkup" in methods

    # callbacks from other chats are ignored
    await bot.handle({"callback_query": {**cq, "message": {"message_id": 5, "chat": {"id": 7}}}})
    assert len(bot.approvals.decided) == 1

    await bot.handle(msg(42, "/stop"))
    assert stopped == [True] and "Стоп-кран" in bot.api.sent()[-1]["text"]
