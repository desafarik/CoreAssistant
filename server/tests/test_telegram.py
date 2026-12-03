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
        if request.url.path.startswith("/file/"):  # file download
            self.calls.append(("download", {"path": request.url.path}))
            return httpx.Response(200, content=b"OggS-voice-from-user")
        token, method = request.url.path.split("/bot", 1)[1].split("/")
        if request.headers.get("content-type", "").startswith("multipart/"):
            body = request.read()
            params = {"multipart": True, "size": len(body), "ogg": b"OggS-reply" in body,
                      "chat_id": 42 if b'name="chat_id"\r\n\r\n42' in body else None}
        else:
            params = json.loads(request.content or b"{}")
        if token not in self.valid:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        self.calls.append((method, params))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "ca_test_bot"}})
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": []})
        if method == "getFile":
            return httpx.Response(200, json={"ok": True, "result": {
                "file_id": params["file_id"], "file_size": 2000, "file_path": "voice/f1.oga"}})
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


class FakeVoice:
    def __init__(self, heard="Напомни купить хлеб."):
        self.heard, self.got, self.spoken = heard, b"", []

    async def transcribe(self, data):
        from coreassistant.voice.engine import Transcript
        self.got = data
        return Transcript(self.heard, 1.0, 0.1)

    async def speak_ogg(self, text):
        self.spoken.append(text)
        return b"OggS-reply"


async def test_voice_message(bot):
    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    bot.voice = FakeVoice()
    asked = []

    async def fake_chat(text, spoken=False):
        asked.append((text, spoken))
        await bot.send_text("Хорошо, напомню.")
        if spoken:
            ogg = await bot.voice.speak_ogg("Хорошо, напомню.")
            await bot.upload("sendVoice", "voice", "reply.ogg", ogg, "audio/ogg", chat_id=42)
    bot._chat = fake_chat

    voice = {"message": {"chat": {"id": 42}, "from": {"username": "ivan"},
                         "voice": {"file_id": "F1", "duration": 2, "mime_type": "audio/ogg"}}}
    await bot.handle(voice)
    assert bot.voice.got == b"OggS-voice-from-user"
    assert ("download", {"path": f"/file/bot{TOKEN}/voice/f1.oga"}) in bot.api.calls
    assert asked == [("Напомни купить хлеб.", True)]
    assert any(p.get("text") == "🎤 Напомни купить хлеб." for p in bot.api.sent())
    sent_voice = [p for m, p in bot.api.calls if m == "sendVoice"]
    assert sent_voice and sent_voice[0]["ogg"] and sent_voice[0]["chat_id"] == 42

    # silence -> a hint, no run
    bot.voice = FakeVoice(heard="")
    await bot.handle(voice)
    assert len(asked) == 1 and "Ничего не расслышал" in bot.api.sent()[-1]["text"]

    # strangers' voice messages are ignored
    before = len(bot.api.calls)
    await bot.handle({"message": {**voice["message"], "chat": {"id": 7}}})
    assert len(bot.api.calls) == before

    # no voice engine -> explanation
    bot.voice = None
    await bot.handle(voice)
    assert "не поддерживаются" in bot.api.sent()[-1]["text"]


async def test_spoken_reply_after_run(bot):
    """_chat(spoken=True) sends the text and then the same reply as a voice message."""
    import asyncio

    from coreassistant.db.models import Chat, Message

    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    bot.voice = FakeVoice()
    run_id = uuid.uuid4()

    class Acc:
        pass

    class Manager:
        tasks = {}

        async def submit(self, chat_id, text, _):
            async with bot.sessions.begin() as s:
                s.add(Message(chat_id=chat_id, role="assistant", content="**Готово**",
                              run_id=run_id))
            a = Acc()
            a.run_id = run_id
            return a
    bot.manager = Manager()
    await bot._chat("сделай", spoken=True)
    await asyncio.sleep(0)
    assert bot.api.sent()[-1]["text"] == "**Готово**"
    assert bot.voice.spoken == ["**Готово**"]
    assert [m for m, _ in bot.api.calls].count("sendVoice") == 1
    async with bot.sessions() as s:
        assert await s.get(Chat, uuid.UUID(bot.link["panel_chat_id"]))


async def test_menu_commands_and_buttons(bot):
    from coreassistant.api import telegram_menu

    class Digest:
        async def build(self):
            return "Дайджест на 03.12: задач сегодня 1", "Сегодня:\n• Позвонить"

    class Tasks:
        async def list_items(self, status, limit):
            class T:
                title, due_at = "Купить хлеб", None
            return [T()]

    class Home:
        connected = True
        calls = []

        async def summary(self):
            lights = [] if self.calls else ["light.kitchen", "light.hall"]
            return "🏠 Дом\n• Кухня: 21.8 °C", lights

        async def call(self, domain, service, ids):
            self.calls.append((f"{domain}.{service}", ids))

    home = Home()
    telegram_menu.install(bot, digest=Digest(), tasks=Tasks(), home=home, tz=lambda: "UTC")
    assert list(bot.commands) == ["today", "home", "tasks", "inbox", "new", "stop", "help"]
    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    await bot.publish_menu()
    menus = [p for m, p in bot.api.calls if m == "setMyCommands"]
    assert menus[-2]["commands"] == [{"command": "start",
                                      "description": "Подключить бота кодом из панели"}]
    assert menus[-1]["scope"] == {"type": "chat", "chat_id": 42}
    assert [c["command"] for c in menus[-1]["commands"]][:3] == ["today", "home", "tasks"]

    await bot.handle(msg(42, "/today"))
    assert bot.api.sent()[-1]["text"].startswith("☀ Дайджест на 03.12")
    await bot.handle(msg(42, "/tasks@ca_test_bot"))
    assert "• Купить хлеб" in bot.api.sent()[-1]["text"]
    await bot.handle(msg(42, "/home"))
    last = bot.api.sent()[-1]
    assert "Кухня: 21.8 °C" in last["text"]
    [[off, refresh]] = last["reply_markup"]["inline_keyboard"]
    assert off["callback_data"] == "cmd:lights_off" and "(2)" in off["text"]
    await bot.handle({"callback_query": {"id": "c", "data": "cmd:lights_off",
                                         "message": {"message_id": 1, "chat": {"id": 42}}}})
    assert home.calls == [("light.turn_off", ["light.kitchen", "light.hall"])]
    answers = [p["text"] for m, p in bot.api.calls if m == "answerCallbackQuery"]
    assert answers[-1] == "Выключено: 2"
    # a stranger's button press does nothing
    await bot.handle({"callback_query": {"id": "c", "data": "cmd:lights_off",
                                         "message": {"message_id": 1, "chat": {"id": 7}}}})
    assert len(home.calls) == 1

    await bot.handle(msg(42, "/help"))
    assert "/home — 🏠" in bot.api.sent()[-1]["text"]
    await bot.handle(msg(42, "/new"))
    first = bot.link["panel_chat_id"]
    await bot.handle(msg(42, "/new"))
    assert bot.link["panel_chat_id"] != first and "Начали новый" in bot.api.sent()[-1]["text"]

    class Pending:
        async def list(self, status, limit):
            class R:
                id, tool_id = uuid.uuid4(), "ha.automation_save"
                reason = "уровень риска L3\n\n🤖 Создать автоматизацию «🤖 Свет»"
            return [R()]
    bot.approvals = Pending()
    await bot.handle(msg(42, "/inbox"))
    last = bot.api.sent()[-1]
    assert "🤖 Создать автоматизацию" in last["text"] and "L3" not in last["text"]
    assert last["reply_markup"]["inline_keyboard"][0][0]["callback_data"].endswith(":y")


async def test_reply_keyboard_buttons(bot):
    from coreassistant.api import telegram_menu

    class Home:
        connected = True

        async def summary(self):
            return "🏠 Дом", []

    class Digest:
        async def build(self):
            return "Дайджест", ""

    telegram_menu.install(bot, digest=Digest(), tasks=None, home=Home(), tz=lambda: "UTC")
    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    kb = bot.keyboard()
    labels = [b["text"] for row in kb["keyboard"] for b in row]
    assert labels == ["☀ Сегодня", "🏠 Дом", "📋 Задачи", "✋ Подтверждения",
                      "🆕 Новый разговор", "❓ Помощь", "⛔ Стоп"]
    assert all(len(row) <= 2 for row in kb["keyboard"]) and kb["is_persistent"]

    await bot.handle(msg(42, "/start"))  # already linked: brings the keyboard back
    assert bot.api.sent()[-1]["reply_markup"]["keyboard"] == kb["keyboard"]
    assert bot.link["keyboard"] == 1

    await bot.handle(msg(42, "🏠 Дом"))  # a button press arrives as plain text
    assert bot.api.sent()[-1]["text"] == "🏠 Дом"
    await bot.handle(msg(42, "☀ Сегодня"))
    assert bot.api.sent()[-1]["text"] == "☀ Дайджест"

    stopped = []

    async def on_stop():
        stopped.append(True)
    bot.on_stop = on_stop
    await bot.handle(msg(42, "⛔ Стоп"))  # asks first: a mistap must not stop everything
    assert not stopped
    [[yes]] = bot.api.sent()[-1]["reply_markup"]["inline_keyboard"]
    await bot.handle({"callback_query": {"id": "c", "data": yes["callback_data"],
                                         "message": {"message_id": 1, "chat": {"id": 42}}}})
    assert stopped == [True]
