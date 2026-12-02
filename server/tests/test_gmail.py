import base64
import email
import email.policy
import json
import time
from email.message import EmailMessage

import httpx
import pytest

from coreassistant.integrations.gmail import Gmail, body_text
from coreassistant.integrations.google import GoogleAccount
from coreassistant.tasks.automations import DigestService
from coreassistant.tools.builtin import mail_tools
from coreassistant.tools.spec import Risk, ToolContext
from tests.test_google import TZ, FakeGoogle, FakeSecrets, connect

ALL = ("openid https://www.googleapis.com/auth/userinfo.email "
       "https://www.googleapis.com/auth/calendar.events "
       "https://www.googleapis.com/auth/gmail.readonly "
       "https://www.googleapis.com/auth/gmail.compose")


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def gmsg(mid, frm, subject, text=None, html=None, labels=("INBOX", "UNREAD"), thread=None,
         msgid=None, attachment=None):
    parts = []
    if text is not None:
        parts.append({"mimeType": "text/plain", "body": {"data": b64(text)}})
    if html is not None:
        parts.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    if attachment:
        parts.append({"mimeType": "application/pdf", "filename": attachment,
                      "body": {"size": 40960, "attachmentId": "A1"}})
    hdrs = [{"name": "From", "value": frm}, {"name": "To", "value": "me@example.com"},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Wed, 02 Dec 2026 10:00:00 +0300"}]
    if msgid:
        hdrs.append({"name": "Message-ID", "value": msgid})
    return {"id": mid, "threadId": thread or f"t-{mid}", "labelIds": list(labels),
            "snippet": (text or "")[:50], "internalDate": str(int(time.time() * 1000)),
            "payload": {"mimeType": "multipart/alternative", "headers": hdrs, "parts": parts}}


class FakeGmail(FakeGoogle):
    def __init__(self):
        super().__init__()
        self.scope = ALL
        self.mail = {
            "m1": gmsg("m1", "Иван <ivan@corp.ru>", "Счёт за декабрь", text="Счёт во вложении.",
                       attachment="invoice.pdf", msgid="<m1@corp.ru>", labels=("INBOX", "UNREAD",
                                                                              "IMPORTANT")),
            "m2": gmsg("m2", "shop@store.ru", "Скидки", html="<p>Скидки<br>до 50%</p>"
                       "<script>x()</script>"),
        }
        self.drafts: dict[str, dict] = {}
        self.sent: list[dict] = []
        self.attachments: dict[str, bytes] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host != "gmail.googleapis.com":
            return super().__call__(req)
        assert req.headers["authorization"].startswith("Bearer at-")
        path = req.url.path.split("/users/me", 1)[1]
        if req.method == "GET" and path == "/messages":
            q = req.url.params.get("q", "")
            ids = [m for m in self.mail if "is:unread" not in q
                   or "UNREAD" in self.mail[m]["labelIds"]]
            return httpx.Response(200, json={"messages": [{"id": i} for i in ids],
                                             "resultSizeEstimate": len(ids)})
        if req.method == "GET" and "/attachments/" in path:
            data = self.attachments.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"data": base64.urlsafe_b64encode(data).decode()
                                             .rstrip("="), "size": len(data)}) if data else \
                httpx.Response(404, json={"error": {"message": "Not Found"}})
        if req.method == "GET" and path.startswith("/messages/"):
            m = self.mail.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=m) if m else httpx.Response(
                404, json={"error": {"message": "Not Found"}})
        if req.method == "POST" and path == "/drafts":
            body = json.loads(req.content)["message"]
            raw = base64.urlsafe_b64decode(body["raw"] + "==")
            did = f"d{len(self.drafts) + 1}"
            parsed = email.message_from_bytes(raw, policy=email.policy.default)
            self.drafts[did] = {"raw": raw, "threadId": body.get("threadId"), "parsed": parsed}
            return httpx.Response(200, json={"id": did, "message": {"id": f"msg-{did}"}})
        if req.method == "GET" and path.startswith("/drafts/"):
            d = self.drafts[path.rsplit("/", 1)[1]]
            p = d["parsed"]
            hdrs = [{"name": k, "value": v} for k, v in p.items()]
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], "message": {
                "id": "x", "payload": {"headers": hdrs}}})
        if req.method == "POST" and path == "/drafts/send":
            did = json.loads(req.content)["id"]
            self.sent.append(self.drafts.pop(did))
            return httpx.Response(200, json={"id": "sent-1"})
        return httpx.Response(404, json={"error": {"message": f"no route {path}"}})


@pytest.fixture
async def gm(acct):
    fake = FakeGmail()
    acct.transport = httpx.MockTransport(fake)
    acct.fake = fake
    await connect(acct)
    return Gmail(acct)


def test_body_text_prefers_plain_and_cleans_html():
    m = gmsg("x", "a@b", "s", html="<style>p{}</style><p>Привет,<br>мир</p><script>1</script>")
    assert body_text(m["payload"]) == "Привет,\nмир"
    m = gmsg("x", "a@b", "s", text="plain", html="<p>html</p>")
    assert body_text(m["payload"]) == "plain"


async def test_search_and_read(gm):
    tools = {t.spec.id: t for t in mail_tools.tools(gm)}
    ctx = ToolContext(run_id=None, principal="secretary", workspace=None)
    r = await tools["mail.search"].invoke({"query": "is:unread"}, ctx)
    assert "m1 |" in r.content and "Иван <ivan@corp.ru> | Счёт за декабрь" in r.content
    assert "важное" in r.content and "непрочитано" in r.content
    r = await tools["mail.read"].invoke({"message_id": "m1"}, ctx)
    assert "Тема: Счёт за декабрь" in r.content and "Вложения: invoice.pdf (40 КБ)" in r.content
    assert "Счёт во вложении." in r.content
    r = await tools["mail.read"].invoke({"message_id": "m2"}, ctx)
    assert "Скидки\nдо 50%" in r.content and "x()" not in r.content
    r = await tools["mail.read"].invoke({"message_id": "nope"}, ctx)
    assert r.is_error and "404" in r.content

    specs = {t.spec.id: t.spec for t in tools.values()}
    assert specs["mail.search"].result_trust == specs["mail.read"].result_trust == "untrusted"
    assert specs["mail.draft"].risk == Risk.DRAFT
    assert specs["mail.send"].risk == Risk.FORBIDDEN_AUTONOMOUS


async def test_reply_draft_and_guarded_send(gm):
    tools = {t.spec.id: t for t in mail_tools.tools(gm)}
    ctx = ToolContext(run_id=None, principal="secretary", workspace=None)
    r = await tools["mail.draft"].invoke({"reply_to_id": "m1", "body": "Спасибо, оплачу."}, ctx)
    assert not r.is_error and "d1" in r.content, r.content
    d = gm.account.fake.drafts["d1"]
    p = d["parsed"]
    assert p["To"] == "Иван <ivan@corp.ru>" and p["Subject"] == "Re: Счёт за декабрь"
    assert p["In-Reply-To"] == "<m1@corp.ru>" and d["threadId"] == "t-m1"
    assert "Спасибо, оплачу." in p.get_payload(decode=True).decode()

    # the approval card must show the real recipient: mismatching args are refused
    r = await tools["mail.send"].invoke({"draft_id": "d1", "to": "evil@x.com",
                                         "subject": "Re: Счёт за декабрь"}, ctx)
    assert r.is_error and "ivan@corp.ru" in r.content and not gm.account.fake.sent
    r = await tools["mail.send"].invoke({"draft_id": "d1", "to": "ivan@corp.ru",
                                         "subject": "Re: Счёт за декабрь"}, ctx)
    assert not r.is_error and "отправлено" in r.content and len(gm.account.fake.sent) == 1

    r = await tools["mail.draft"].invoke({"body": "текст"}, ctx)
    assert r.is_error and "получатель" in r.content


async def test_mail_scope_missing(acct):
    await connect(acct)  # FakeGoogle grants calendar only
    gm = Gmail(acct)
    assert acct.has("calendar") and not acct.has("mail")
    r = await mail_tools.tools(gm)[0].invoke({}, ToolContext(None, "secretary", None))
    assert r.is_error and "не был дан доступ к почте" in r.content


async def test_digest_lists_unread(gm):
    total, lines = await gm.digest_lines()
    assert total == 2 and lines[0] == "• ❗ Иван — Счёт за декабрь"

    class Notifier:
        async def send(self, *a, **k):
            pass

    class Tasks:
        async def list_items(self, status):
            return []

    d = DigestService(gm.account.sessions, Tasks(), tz=lambda: TZ, notifier=Notifier())
    d.gmail = gm
    _, body = await d.build()
    assert "Непрочитанные письма за сутки: 2" in body and "Скидки" in body


def test_mime_roundtrip_sanity():
    m = EmailMessage()
    m["To"] = "a@b.c"
    m.set_content("тест")
    assert "a@b.c" in m.as_string()


async def test_account_reload_keeps_features(gm):
    a2 = GoogleAccount(gm.account.sessions, gm.account.secrets, tz=lambda: TZ)
    await a2.load()
    assert a2.has("mail") and a2.has("calendar")
    assert isinstance(FakeSecrets(), FakeSecrets)
