"""Gmail over REST: search, read, drafts, send a draft. Uses the GoogleAccount sign-in.

Scopes: gmail.readonly (read) and gmail.compose (create drafts, send). Nothing is deleted,
archived or marked: the mailbox is not changed except for drafts and sent messages.
"""

import base64
import re
from datetime import datetime
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from coreassistant.integrations.google import GoogleAccount

API = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_BODY = 8000
MAX_ATTACHMENT = 25 * 1024 * 1024
# email.utils.getaddresses (strict since 3.12.x) returns nothing for headers with
# non-ASCII display names ("Иван <ivan@x.ru>"), so addresses are extracted directly.
_ADDR = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def addresses(*values: str) -> set[str]:
    return {a.lower() for v in values for a in _ADDR.findall(v or "")}


def _b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def html_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
                                "blockquote", "table"]):
        block.append("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def body_text(payload: dict) -> str:
    """Plain text of a message: text/plain if present, otherwise text/html converted."""
    plain, html = [], []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        if part.get("filename"):
            return  # attachment
        data = (part.get("body") or {}).get("data")
        if data and mime == "text/plain":
            plain.append(_b64d(data).decode("utf-8", "replace"))
        elif data and mime == "text/html":
            html.append(_b64d(data).decode("utf-8", "replace"))
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    text = "\n".join(plain).strip() or html_text("\n".join(html))
    return text.replace("\r\n", "\n")


def attachments(payload: dict) -> list[str]:
    out = []

    def walk(part: dict) -> None:
        if part.get("filename"):
            size = (part.get("body") or {}).get("size", 0)
            out.append(f"{part['filename']} ({max(1, size // 1024)} КБ)")
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    return out


def attachment_parts(payload: dict) -> list[dict]:
    """Attached files: filename, mime, size and where the bytes are (id or inline data)."""
    out: list[dict] = []

    def walk(part: dict) -> None:
        body = part.get("body") or {}
        if part.get("filename"):
            out.append({"filename": part["filename"], "mime": part.get("mimeType", ""),
                        "size": body.get("size", 0), "attachment_id": body.get("attachmentId"),
                        "data": body.get("data")})
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    return out


def headers(msg: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers", [])}


class Gmail:
    def __init__(self, account: GoogleAccount):
        self.account = account

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.account.tz())

    async def _api(self, method: str, path: str, **kw) -> dict:
        self.account.require("mail")
        return await self.account.api(method, API + path, **kw)

    # ---------- reading ----------

    async def search(self, query: str = "", limit: int = 20) -> list[dict]:
        """Messages matching a Gmail query (same syntax as the Gmail search box)."""
        body = await self._api("GET", "/messages", params={
            "q": query or "in:inbox", "maxResults": max(1, min(limit, 50))})
        out = []
        for ref in body.get("messages", []):
            out.append(await self._api("GET", f"/messages/{quote(ref['id'], safe='')}", params={
                "format": "metadata", "metadataHeaders": ["From", "To", "Subject", "Date"]}))
        return out

    async def get(self, message_id: str) -> dict:
        return await self._api("GET", f"/messages/{quote(message_id, safe='')}",
                               params={"format": "full"})

    async def attachment(self, message_id: str, filename: str) -> tuple[dict, bytes]:
        """(part info, bytes) of one attachment, found by its file name."""
        msg = await self.get(message_id)
        parts = attachment_parts(msg.get("payload") or {})
        want = filename.strip().lower()
        part = (next((p for p in parts if p["filename"].lower() == want), None)
                or next((p for p in parts if want and want in p["filename"].lower()), None))
        if part is None:
            names = ", ".join(p["filename"] for p in parts) or "вложений нет"
            raise ValueError(f"вложение «{filename}» не найдено (в письме: {names})")
        if part["size"] > MAX_ATTACHMENT:
            raise ValueError(f"вложение больше {MAX_ATTACHMENT // 1048576} МБ")
        data = part["data"]
        if not data and part["attachment_id"]:
            body = await self._api("GET", f"/messages/{quote(message_id, safe='')}/attachments/"
                                          f"{quote(part['attachment_id'], safe='')}")
            data = body.get("data", "")
        return part, base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)) if data else b""

    def when(self, msg: dict) -> str:
        try:
            ts = int(msg.get("internalDate", "0")) / 1000
            return f"{datetime.fromtimestamp(ts, self.zone()):%d.%m.%Y %H:%M}"
        except (TypeError, ValueError):
            h = headers(msg).get("date", "")
            try:
                return f"{parsedate_to_datetime(h).astimezone(self.zone()):%d.%m.%Y %H:%M}"
            except (TypeError, ValueError):
                return h

    def line(self, msg: dict) -> str:
        h = headers(msg)
        flags = []
        labels = msg.get("labelIds") or []
        if "UNREAD" in labels:
            flags.append("непрочитано")
        if "IMPORTANT" in labels:
            flags.append("важное")
        return " | ".join([msg.get("id", ""), self.when(msg), h.get("from", "?"),
                           h.get("subject") or "(без темы)", ", ".join(flags) or "-",
                           (msg.get("snippet") or "")[:160]])

    def full_text(self, msg: dict, limit: int = MAX_BODY) -> str:
        h = headers(msg)
        text = body_text(msg.get("payload") or {})
        if len(text) > limit:
            text = text[:limit] + f"\n… (обрезано, всего {len(text)} символов)"
        att = attachments(msg.get("payload") or {})
        lines = [f"id: {msg.get('id')}", f"thread: {msg.get('threadId')}",
                 f"Дата: {self.when(msg)}", f"От: {h.get('from', '?')}",
                 f"Кому: {h.get('to', '')}"]
        if h.get("cc"):
            lines.append(f"Копия: {h['cc']}")
        lines.append(f"Тема: {h.get('subject') or '(без темы)'}")
        if att:
            lines.append("Вложения: " + ", ".join(att))
        return "\n".join(lines) + "\n\n" + text

    # ---------- drafts ----------

    async def create_draft(self, to: str, subject: str, body: str, *, cc: str = "",
                           reply_to_id: str | None = None) -> dict:
        m = EmailMessage()
        thread_id = None
        if reply_to_id:
            orig = await self._api("GET", f"/messages/{quote(reply_to_id, safe='')}", params={
                "format": "metadata",
                "metadataHeaders": ["From", "Reply-To", "Subject", "Message-ID", "References"]})
            oh = headers(orig)
            thread_id = orig.get("threadId")
            to = to or oh.get("reply-to") or oh.get("from", "")
            if not subject:
                s = oh.get("subject", "")
                subject = s if s.lower().startswith(("re:", "ответ:")) else f"Re: {s}"
            if oh.get("message-id"):
                m["In-Reply-To"] = oh["message-id"]
                m["References"] = (oh.get("references", "") + " " + oh["message-id"]).strip()
        if not addresses(to):
            raise ValueError("не указан получатель (to)")
        m["To"] = to
        if cc:
            m["Cc"] = cc
        m["Subject"] = subject or "(без темы)"
        m.set_content(body)
        raw = base64.urlsafe_b64encode(m.as_bytes()).decode()
        message = {"raw": raw}
        if thread_id:
            message["threadId"] = thread_id
        return await self._api("POST", "/drafts", json={"message": message})

    async def get_draft(self, draft_id: str) -> dict:
        return await self._api("GET", f"/drafts/{quote(draft_id, safe='')}",
                               params={"format": "full"})

    async def send_draft(self, draft_id: str) -> dict:
        return await self._api("POST", "/drafts/send", json={"id": draft_id})

    @staticmethod
    def recipients(msg: dict) -> set[str]:
        h = headers(msg)
        return addresses(h.get("to", ""), h.get("cc", ""), h.get("bcc", ""))

    # ---------- digest ----------

    async def digest_lines(self, limit: int = 8) -> tuple[int, list[str]]:
        """Unread inbox mail of the last day: (count, '• Отправитель — Тема')."""
        body = await self._api("GET", "/messages", params={
            "q": "in:inbox is:unread newer_than:1d", "maxResults": 50})
        refs = body.get("messages", [])
        lines = []
        for ref in refs[:limit]:
            msg = await self._api("GET", f"/messages/{quote(ref['id'], safe='')}", params={
                "format": "metadata", "metadataHeaders": ["From", "Subject"]})
            h = headers(msg)
            name, addr = parseaddr(h.get("from", ""))
            mark = "❗ " if "IMPORTANT" in (msg.get("labelIds") or []) else ""
            lines.append(f"• {mark}{name or addr} — {h.get('subject') or '(без темы)'}")
        total = body.get("resultSizeEstimate", len(refs)) if len(refs) >= 50 else len(refs)
        return total, lines
