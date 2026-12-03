"""Telegram bot: notifications, approvals with buttons, quick chat, voice messages,
documents both ways (files sent to the bot land in uploads/, files the assistant made
are sent back as documents), a keyboard of buttons under the input field (Telegram's
reply keyboard, the «squares» icon) and the same actions as commands in the «Menu»; they
are answered by code, not by the model — today, home, tasks, approvals, new chat, stop.

Long polling (getUpdates) — the server never needs a public address. Only the linked
chat is served: linking is done with a one-time code shown in the panel
(``/start <code>``). Everything else is ignored.
"""

import asyncio
import contextlib
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select

from coreassistant.db.models import AppSetting, Chat, Message
from coreassistant.documents import FILE_LINK, linked_files, save_unique

log = logging.getLogger(__name__)
TOKEN_SECRET = "telegram_bot_token"
SETTINGS_KEY = "telegram"
API = "https://api.telegram.org"
MAX_TEXT = 4000
MAX_VOICE_BYTES = 20 * 1024 * 1024  # Bot API getFile limit
MAX_SEND_BYTES = 50 * 1024 * 1024  # Bot API sendDocument limit
UPLOADS = "uploads"
KEYBOARD_VERSION = 1  # bump when the buttons change: the linked chat gets the new set

Reply = str | tuple[str, list[dict] | None]


@dataclass(slots=True)
class Command:
    description: str  # shown in Telegram's menu
    handler: Callable[[], Awaitable[Reply | list[Reply]]]
    button: str | None = None  # label on the keyboard under the input field


class TelegramBot:
    name = "telegram"

    def __init__(self, sessions, secrets_store, *,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.sessions = sessions
        self.secrets = secrets_store
        self.transport = transport
        self.token: str | None = None
        self.link: dict = {}  # {"chat_id", "username", "linked_at", "panel_chat_id"}
        self.code: tuple[str, datetime] | None = None
        self.bot_info: dict = {}
        self.last_error: str | None = None
        # set by the composition root
        self.manager = None
        self.approvals = None
        self.audit = None
        self.on_stop = None  # async callable: engage kill switch
        self.voice = None  # VoiceEngine: speech in, spoken replies out
        self.workspace = None  # Path: received documents are saved under uploads/
        self._task: asyncio.Task | None = None
        self._offset = 0
        # menu: name -> Command (order = order in the menu); buttons: "cmd:<name>" -> handler
        self.commands: dict[str, Command] = {
            "inbox": Command("✋ Ждут подтверждения", self._inbox, "✋ Подтверждения"),
            "new": Command("🆕 Новый разговор (забыть контекст)", self._new_chat,
                           "🆕 Новый разговор"),
            "stop": Command("⛔ Стоп-кран: остановить все действия", self._stop),
            "help": Command("❓ Что умеет бот", self._help, "❓ Помощь"),
        }
        self.buttons: dict[str, Callable[[], Awaitable[str]]] = {"stop_yes": self._stop}
        self._menu_for: int | None = None  # chat the menu was last published to

    # ---------- configuration ----------

    async def load(self) -> None:
        self.token = await self.secrets.get(TOKEN_SECRET)
        async with self.sessions() as s:
            row = await s.get(AppSetting, SETTINGS_KEY)
        self.link = dict(row.value) if row else {}

    async def _save_link(self) -> None:
        async with self.sessions.begin() as s:
            row = await s.get(AppSetting, SETTINGS_KEY)
            if row is None:
                s.add(AppSetting(key=SETTINGS_KEY, value=self.link))
            else:
                row.value = dict(self.link)

    async def set_token(self, token: str | None) -> dict:
        await self.stop()
        if token:
            old, self.token = self.token, token
            try:
                info = await self.call("getMe")
            except Exception:
                self.token = old  # keep the working bot if the new token is wrong
                await self.start()
                raise
            await self.secrets.set(TOKEN_SECRET, token)
            self.bot_info = info
        else:
            await self.secrets.delete(TOKEN_SECRET)
            self.token, self.bot_info = None, {}
        await self.start()
        return self.status()

    def new_code(self) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        self.code = (code, datetime.now(UTC) + timedelta(minutes=15))
        return code

    async def unlink(self) -> None:
        self.link = {}
        await self._save_link()

    def status(self) -> dict:
        running = bool(self._task and not self._task.done())
        return {"configured": bool(self.token), "running": running,
                "bot": self.bot_info.get("username"), "linked": bool(self.link.get("chat_id")),
                "linked_user": self.link.get("username"), "linked_at": self.link.get("linked_at"),
                "last_error": self.last_error}

    # ---------- Bot API ----------

    async def call(self, method: str, timeout: float = 30, **params) -> dict:  # noqa: ASYNC109
        if not self.token:
            raise RuntimeError("токен бота не задан")
        async with httpx.AsyncClient(timeout=timeout + 10, transport=self.transport) as c:
            r = await c.post(f"{API}/bot{self.token}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description', r.status_code)}")
        return data.get("result")

    async def upload(self, method: str, field: str, filename: str, data: bytes,
                     mime: str, **params) -> dict:
        if not self.token:
            raise RuntimeError("токен бота не задан")
        async with httpx.AsyncClient(timeout=120, transport=self.transport) as c:
            r = await c.post(f"{API}/bot{self.token}/{method}",
                             data={k: str(v) for k, v in params.items()},
                             files={field: (filename, data, mime)})
        res = r.json()
        if not res.get("ok"):
            raise RuntimeError(f"Telegram {method}: {res.get('description', r.status_code)}")
        return res.get("result")

    async def download(self, file_id: str) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        if (info.get("file_size") or 0) > MAX_VOICE_BYTES:
            raise ValueError("файл больше 20 МБ")
        async with httpx.AsyncClient(timeout=120, transport=self.transport) as c:
            r = await c.get(f"{API}/file/bot{self.token}/{info['file_path']}")
        r.raise_for_status()
        return r.content

    async def send_text(self, text: str, buttons: list | None = None) -> list[int]:
        chat_id = self.link.get("chat_id")
        if not chat_id:
            raise RuntimeError("чат Telegram не привязан")
        ids = []
        chunks = [text[i:i + MAX_TEXT] for i in range(0, len(text), MAX_TEXT)] or [""]
        for i, chunk in enumerate(chunks):
            params = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if buttons and i == len(chunks) - 1:
                params["reply_markup"] = {"inline_keyboard": [[
                    {"text": b["text"], "callback_data": b["data"]} for b in buttons]]}
            ids.append((await self.call("sendMessage", **params))["message_id"])
        return ids

    async def deliver(self, n, buttons: list) -> dict:
        """NotificationService channel."""
        if not (self.token and self.link.get("chat_id")):
            return {"ok": False, "skipped": "не настроен"}
        text = f"🔔 {n.title}" + (f"\n\n{n.body}" if n.body else "")
        await self.send_text(text, buttons)
        return {"ok": True}

    # ---------- menu ----------

    def add_command(self, name: str, command: Command, *, before: str | None = "inbox") -> None:
        """Register a command; it goes before ``before`` in the menu (end if missing)."""
        items = [(k, v) for k, v in self.commands.items() if k != name]
        at = next((i for i, (k, _) in enumerate(items) if k == before), len(items))
        items.insert(at, (name, command))
        self.commands = dict(items)

    async def publish_menu(self) -> None:
        """Telegram's «Menu» button: full list for the linked chat, only /start for others."""
        await self.call("setMyCommands", commands=[
            {"command": "start", "description": "Подключить бота кодом из панели"}])
        chat_id = self.link.get("chat_id")
        if chat_id:
            await self.call("setMyCommands", scope={"type": "chat", "chat_id": chat_id},
                            commands=[{"command": k, "description": c.description[:256]}
                                      for k, c in self.commands.items()])
            await self.call("setChatMenuButton", chat_id=chat_id,
                            menu_button={"type": "commands"})
        self._menu_for = chat_id

    def keyboard(self) -> dict:
        """Buttons under the input field, two per row; ⛔ last (it asks before stopping)."""
        labels = [c.button for c in self.commands.values() if c.button] + ["⛔ Стоп"]
        rows = [labels[i:i + 2] for i in range(0, len(labels), 2)]
        return {"keyboard": [[{"text": t} for t in row] for row in rows],
                "resize_keyboard": True, "is_persistent": True,
                "input_field_placeholder": "Напишите или нажмите кнопку"}

    async def show_keyboard(self, text: str = "Кнопки — под полем ввода (если скрыты — значок "
                                               "с квадратиками в поле ввода).") -> None:
        await self.call("sendMessage", chat_id=self.link["chat_id"], text=text,
                        reply_markup=self.keyboard())
        if self.link.get("keyboard") != KEYBOARD_VERSION:
            self.link["keyboard"] = KEYBOARD_VERSION
            await self._save_link()

    def _button_command(self, text: str) -> str | None:
        if text == "⛔ Стоп":
            return "stop_ask"
        return next((k for k, c in self.commands.items() if c.button == text), None)

    async def _stop_ask(self) -> Reply:
        return ("Включить стоп-кран? Все текущие действия ассистента остановятся, снять — в "
                "панели (Система).", [{"text": "⛔ Да, остановить", "data": "cmd:stop_yes"}])

    async def _run_command(self, name: str) -> None:
        try:
            out = await (self._stop_ask() if name == "stop_ask" else
                         self.commands[name].handler())
        except Exception as e:  # noqa: BLE001 — the user should see why
            log.exception("telegram command /%s failed", name)
            out = f"Не получилось: {str(e)[:300]}"
        for item in out if isinstance(out, list) else [out]:
            text, buttons = item if isinstance(item, tuple) else (item, None)
            await self.send_text(text, buttons)

    async def _help(self) -> str:
        lines = ["Пишите или говорите голосом — отвечу как в панели. Можно прислать файл или "
                 "фото. Команды (кнопка «Меню» слева от поля ввода):"]
        lines += [f"/{k} — {c.description}" for k, c in self.commands.items()]
        return "\n".join(lines)

    async def _stop(self) -> str:
        if self.on_stop:
            await self.on_stop()
        return "⛔ Стоп-кран включён: все ходы остановлены. Снять — в панели, раздел «Система»."

    async def _new_chat(self) -> str:
        async with self.sessions.begin() as s:
            chat = Chat(title=f"Telegram {datetime.now(UTC):%d.%m %H:%M}")
            s.add(chat)
        self.link["panel_chat_id"] = str(chat.id)
        await self._save_link()
        return ("🆕 Начали новый разговор: прежний остался в панели, сюда он больше не "
                "подмешивается.")

    async def _inbox(self) -> list[Reply]:
        if not self.approvals:
            return ["Подтверждения недоступны."]
        rows = await self.approvals.list("pending", limit=10)
        if not rows:
            return ["✋ Ничего не ждёт вашего решения."]
        out: list[Reply] = []
        for row in rows:
            reason = (row.reason or "").split("\n\n", 1)
            body = reason[1] if len(reason) > 1 else reason[0]
            out.append((f"✋ {row.tool_id}\n{body}"[:3000],
                        [{"text": "✅ Разрешить", "data": f"ap:{row.id}:y"},
                         {"text": "❌ Отклонить", "data": f"ap:{row.id}:n"}]))
        return out

    # ---------- polling ----------

    async def start(self) -> None:
        if self.token and not (self._task and not self._task.done()):
            self._task = asyncio.create_task(self._poll(), name="telegram")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
            self._task = None

    async def _poll(self) -> None:
        backoff = 1
        if not self.bot_info:
            with contextlib.suppress(Exception):
                self.bot_info = await self.call("getMe")
        with contextlib.suppress(Exception):
            await self.publish_menu()
        if self.link.get("chat_id") and self.link.get("keyboard") != KEYBOARD_VERSION:
            with contextlib.suppress(Exception):
                await self.show_keyboard("Появились кнопки быстрых действий — они под полем "
                                         "ввода.")
        while True:
            try:
                started = asyncio.get_running_loop().time()
                updates = await self.call("getUpdates", timeout=25, offset=self._offset,
                                          allowed_updates=["message", "callback_query"])
                self.last_error, backoff = None, 1
                if not updates and asyncio.get_running_loop().time() - started < 1:
                    await asyncio.sleep(1)  # long polling not honoured: don't spin
                for u in updates:
                    self._offset = u["update_id"] + 1
                    try:
                        await self.handle(u)
                    except Exception:  # noqa: BLE001
                        log.exception("telegram update failed")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — network/TLS: back off and retry
                self.last_error = f"{type(e).__name__}: {e}"[:300]
                await asyncio.sleep(min(backoff, 60))
                backoff *= 2

    async def handle(self, u: dict) -> None:
        if "callback_query" in u:
            return await self._callback(u["callback_query"])
        msg = u.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        text = (msg.get("text") or "").strip()
        audio = msg.get("voice") or msg.get("audio")
        if chat_id and audio and not text and chat_id == self.link.get("chat_id"):
            return await self._voice(audio)
        if chat_id and chat_id == self.link.get("chat_id") and (
                msg.get("document") or msg.get("photo")):
            return await self._document(msg)
        if not chat_id or not text:
            return
        if text.startswith("/start"):
            return await self._start(chat_id, msg, text)
        if chat_id != self.link.get("chat_id"):
            return  # strangers are ignored entirely
        if text == "/стоп":
            text = "/stop"
        if text.startswith("/"):
            name = text[1:].split()[0].split("@")[0].lower() if len(text) > 1 else ""
            if name in ("menu", "keyboard"):
                return await self.show_keyboard()
            if name in self.commands:
                return await self._run_command(name)
        name = self._button_command(text)
        if name:
            return await self._run_command(name)
        await self._chat(text)

    async def _start(self, chat_id: int, msg: dict, text: str) -> None:
        parts = text.split()
        code = parts[1] if len(parts) > 1 else ""
        ok = self.code and code == self.code[0] and datetime.now(UTC) < self.code[1]
        if not ok:
            if chat_id == self.link.get("chat_id"):  # already linked: just bring the buttons
                return await self.show_keyboard()
            if chat_id != self.link.get("chat_id"):
                await self.call("sendMessage", chat_id=chat_id,
                                text="Чтобы подключить бота, возьмите код в панели CoreAssistant "
                                     "(Система → Telegram) и отправьте: /start КОД")
            return
        self.code = None
        user = msg.get("from") or {}
        self.link = {"chat_id": chat_id, "username": user.get("username") or user.get("first_name"),
                     "linked_at": datetime.now(UTC).isoformat()}
        await self._save_link()
        with contextlib.suppress(Exception):
            await self.publish_menu()
        if self.audit:
            await self.audit.write("telegram", "telegram", target=str(chat_id), status="linked")
        await self.show_keyboard("✅ Подключено. Сюда будут приходить напоминания и запросы "
                                 "на подтверждение. Можно писать ассистенту прямо здесь, а "
                                 "быстрые действия — кнопками под полем ввода.")

    async def _callback(self, cq: dict) -> None:
        data = cq.get("data") or ""
        chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id")
        if chat_id != self.link.get("chat_id"):
            return
        answer = "Неизвестная кнопка"
        if data.startswith("cmd:") and data[4:] in self.buttons:
            try:
                answer = await self.buttons[data[4:]]()
            except Exception as e:  # noqa: BLE001
                answer = f"Не получилось: {str(e)[:150]}"
            if self.audit:
                await self.audit.write("telegram", "button", target=data[4:])
        elif data.startswith("ap:") and self.approvals:
            _, aid, decision = data.split(":")
            try:
                row = await self.approvals.decide(uuid.UUID(aid), approve=decision == "y",
                                                  by=None, comment="через Telegram")
                answer = "Разрешено" if row.status == "approved" else "Отклонено"
                if self.audit:
                    await self.audit.write("telegram", "approval", target=row.tool_id,
                                           status=row.status, risk=row.risk, run_id=row.run_id,
                                           details={"approval_id": aid})
            except Exception as e:  # noqa: BLE001
                answer = str(e)[:150]
        with contextlib.suppress(Exception):
            await self.call("answerCallbackQuery", callback_query_id=cq["id"], text=answer)
        with contextlib.suppress(Exception):
            m = cq["message"]
            await self.call("editMessageReplyMarkup", chat_id=chat_id,
                            message_id=m["message_id"], reply_markup={"inline_keyboard": []})
            await self.call("sendMessage", chat_id=chat_id, text=f"→ {answer}")

    async def _voice(self, audio: dict) -> None:
        if not self.voice:
            return await self.send_text("Голосовые сообщения не поддерживаются на этом сервере.")
        with contextlib.suppress(Exception):
            await self.call("sendChatAction", chat_id=self.link["chat_id"], action="typing")
        try:
            data = await self.download(audio["file_id"])
            heard = (await self.voice.transcribe(data)).text
        except Exception as e:  # noqa: BLE001 — not set up / bad audio / network
            return await self.send_text(f"🎤 Не удалось распознать: {str(e)[:300]}")
        if not heard:
            return await self.send_text("🎤 Ничего не расслышал — попробуйте ещё раз.")
        await self.send_text(f"🎤 {heard}")
        await self._chat(heard, spoken=True)

    async def _document(self, msg: dict) -> None:
        caption = (msg.get("caption") or "").strip()
        if msg.get("document"):
            doc = msg["document"]
            default = "Посмотри этот файл и коротко расскажи, что в нём."
        else:  # a photo: the largest of the sizes Telegram offers
            doc = dict(max(msg["photo"], key=lambda p: p.get("file_size") or 0))
            doc["file_name"] = f"photo-{doc.get('file_unique_id', 'telegram')}.jpg"
            default = "Посмотри это фото: если на нём текст или документ — расскажи, что там."
        if self.workspace is None:
            return await self.send_text("Приём файлов не настроен на сервере.")
        if (doc.get("file_size") or 0) > MAX_VOICE_BYTES:
            return await self.send_text("📎 Файл больше 20 МБ — Telegram не отдаёт ботам такие "
                                        "файлы. Загрузите его в панели (скрепка в чате).")
        try:
            data = await self.download(doc["file_id"])
            name = doc.get("file_name") or f"telegram-{doc.get('file_unique_id', 'file')}"
            rel = await asyncio.to_thread(save_unique, self.workspace, UPLOADS, name, data)
        except Exception as e:  # noqa: BLE001 — network, disk
            return await self.send_text(f"📎 Не удалось получить файл: {str(e)[:300]}")
        if self.audit:
            await self.audit.write("telegram", "file_upload", target=rel,
                                   details={"size": len(data)})
        await self.send_text(f"📎 Получил: {rel}")
        await self._chat(f"{caption or default}\nФайл: {rel}")

    async def _send_files(self, reply: str) -> None:
        """Documents the assistant linked as [name](#file:path) go out as Telegram files."""
        if self.workspace is None:
            return
        files = await asyncio.to_thread(linked_files, self.workspace, reply, MAX_SEND_BYTES)
        for target in files:
            try:
                data = await asyncio.to_thread(target.read_bytes)
                if target.suffix.lower() in (".png", ".jpg", ".jpeg") and len(data) < 10 << 20:
                    await self.upload("sendPhoto", "photo", target.name, data,
                                      "image/png" if target.suffix.lower() == ".png"
                                      else "image/jpeg", chat_id=self.link["chat_id"])
                else:
                    await self.upload("sendDocument", "document", target.name, data,
                                      "application/octet-stream", chat_id=self.link["chat_id"])
            except Exception:  # noqa: BLE001 — the text reply is already there
                log.exception("telegram document send failed")

    async def _chat(self, text: str, spoken: bool = False) -> None:
        chat_id = await self._panel_chat()
        with contextlib.suppress(Exception):
            await self.call("sendChatAction", chat_id=self.link["chat_id"], action="typing")
        try:
            acc = await self.manager.submit(chat_id, text, None)
        except Exception as e:  # noqa: BLE001 — e.g. kill switch
            return await self.send_text(f"Не принято: {e}")
        task = self.manager.tasks.get(acc.run_id)
        if task:
            with contextlib.suppress(BaseException):
                await asyncio.shield(task)
        async with self.sessions() as s:
            reply = await s.scalar(select(Message.content).where(
                Message.run_id == acc.run_id, Message.role == "assistant"))
        shown = FILE_LINK.sub(lambda m: ("🖼 график" if m.group(0).startswith("!")
                                         else f"📄 {m.group(1)}"), reply or "")
        await self.send_text(shown or "(ответа нет — см. панель)")
        if reply and "#file:" in reply:
            await self._send_files(reply)
        if spoken and reply and self.voice:
            try:
                with contextlib.suppress(Exception):
                    await self.call("sendChatAction", chat_id=self.link["chat_id"],
                                    action="record_voice")
                ogg = await self.voice.speak_ogg(reply)
                await self.upload("sendVoice", "voice", "reply.ogg", ogg, "audio/ogg",
                                  chat_id=self.link["chat_id"])
            except Exception:  # noqa: BLE001 — the text reply is already there
                log.exception("telegram voice reply failed")

    async def _panel_chat(self) -> uuid.UUID:
        cid = self.link.get("panel_chat_id")
        async with self.sessions.begin() as s:
            if cid and await s.get(Chat, uuid.UUID(cid)):
                return uuid.UUID(cid)
            chat = Chat(title="Telegram")
            s.add(chat)
        self.link["panel_chat_id"] = str(chat.id)
        await self._save_link()
        return chat.id
