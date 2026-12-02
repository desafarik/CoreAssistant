import base64
import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest

from coreassistant.admin.config import merge_new_grants
from coreassistant.db.engine import make_engine, make_sessionmaker
from coreassistant.db.models import Base
from coreassistant.integrations.google import (
    REFRESH_SECRET,
    Calendar,
    GoogleAccount,
    GoogleError,
    GoogleNotConnected,
)
from coreassistant.tools.builtin import calendar_tools
from coreassistant.tools.spec import ToolContext

CID = "123-abc.apps.googleusercontent.com"
TZ = "Europe/Moscow"
MSK = ZoneInfo(TZ)


class FakeSecrets:
    def __init__(self):
        self.data = {}

    async def get(self, name):
        return self.data.get(name)

    async def set(self, name, value):
        self.data[name] = value

    async def delete(self, name):
        self.data.pop(name, None)


def id_token(email):
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=")
    return f"h.{payload.decode()}.s"


class FakeGoogle:
    """Token endpoint + Calendar events API (primary calendar) in memory."""

    def __init__(self):
        self.events: dict[str, dict] = {}
        self.token_calls: list[dict] = []
        self.api_calls: list[tuple[str, str, dict]] = []
        self.refresh_ok = True
        self.revoked = []
        self.scope = ("openid https://www.googleapis.com/auth/userinfo.email "
                      "https://www.googleapis.com/auth/calendar.events")

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = req.url
        if url.host == "oauth2.googleapis.com" and url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.token_calls.append(form)
            if form["client_secret"] != "sec-1":
                return httpx.Response(401, json={"error": "invalid_client"})
            if form["grant_type"] == "authorization_code":
                if form["code"] != "good-code" or not form.get("code_verifier"):
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={
                    "access_token": "at-1", "expires_in": 3600, "refresh_token": "rt-1",
                    "scope": self.scope,
                    "id_token": id_token("me@example.com")})
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant",
                                                 "error_description": "Token has been expired"})
            return httpx.Response(200, json={"access_token": f"at-{len(self.token_calls)}",
                                             "expires_in": 3600})
        if url.path == "/revoke":
            self.revoked.append(req.content)
            return httpx.Response(200)
        assert req.headers["authorization"].startswith("Bearer at-")
        path = url.path.split("/calendars/primary/events", 1)[1]
        body = json.loads(req.content) if req.content else {}
        self.api_calls.append((req.method, path, dict(url.params)))
        if req.method == "GET" and not path:
            items = sorted(self.events.values(), key=lambda e: json.dumps(e["start"]))
            q = url.params.get("q")
            return httpx.Response(200, json={"items": [e for e in items
                                                       if not q or q in e["summary"]]})
        if req.method == "POST":
            eid = f"ev{len(self.events) + 1}"
            self.events[eid] = {"id": eid, **body, "organizer": {"self": True}}
            return httpx.Response(200, json=self.events[eid])
        eid = path.strip("/")
        if eid not in self.events:
            return httpx.Response(404, json={"error": {"message": "Not Found"}})
        if req.method == "GET":
            return httpx.Response(200, json=self.events[eid])
        if req.method == "PATCH":
            self.events[eid].update(body)
            return httpx.Response(200, json=self.events[eid])
        if req.method == "DELETE":
            del self.events[eid]
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture
async def acct(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    g = FakeGoogle()
    a = GoogleAccount(make_sessionmaker(engine), FakeSecrets(), tz=lambda: TZ,
                      transport=httpx.MockTransport(g))
    a.fake = g
    yield a
    await engine.dispose()


async def connect(a: GoogleAccount) -> None:
    await a.set_client(CID, "sec-1")
    url = a.auth_url("http://127.0.0.1:8100/api/v1/integrations/google/callback")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    await a.finish(q["state"], "good-code", None)


async def test_oauth_flow(acct):
    with pytest.raises(ValueError):
        await acct.set_client("not-a-client-id", "x")
    with pytest.raises(GoogleNotConnected):
        acct.auth_url("http://127.0.0.1/cb")
    await acct.set_client(CID, "sec-1")
    assert acct.status()["configured"] and not acct.connected
    url = acct.auth_url("http://127.0.0.1:8100/api/v1/integrations/google/callback")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["client_id"] == CID and q["code_challenge_method"] == "S256"
    assert q["access_type"] == "offline" and "calendar.events" in q["scope"]

    with pytest.raises(ValueError):  # forged / unknown state
        await acct.finish("forged", "good-code", None)
    email = await acct.finish(q["state"], "good-code", None)
    assert email == "me@example.com" and acct.connected
    assert acct.secrets.data[REFRESH_SECRET] == "rt-1"
    sent = acct.fake.token_calls[-1]
    assert sent["code_verifier"] and sent["redirect_uri"].endswith("/google/callback")
    with pytest.raises(ValueError):  # state is single-use
        await acct.finish(q["state"], "good-code", None)

    # reload from storage (server restart)
    again = GoogleAccount(acct.sessions, acct.secrets, tz=lambda: TZ,
                          transport=acct.transport)
    await again.load()
    assert again.connected and again.status()["email"] == "me@example.com"
    assert await again.access_token() == f"at-{len(acct.fake.token_calls)}"  # refreshed

    await acct.disconnect()
    assert not acct.connected and REFRESH_SECRET not in acct.secrets.data
    assert acct.fake.revoked


async def test_denied_and_expired(acct):
    await acct.set_client(CID, "sec-1")
    url = acct.auth_url("http://127.0.0.1/cb")
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(GoogleError):
        await acct.finish(state, None, "access_denied")
    assert not acct.connected

    await connect(acct)
    acct._access = None
    acct.fake.refresh_ok = False  # e.g. 7-day token of an app left in "Testing"
    with pytest.raises(GoogleNotConnected) as e:
        await acct.access_token()
    assert "подключите Google заново" in str(e.value)
    assert not acct.connected and acct.status()["last_error"]


async def test_calendar_tools(acct):
    cal = Calendar(acct)
    tools = {t.spec.id: t for t in calendar_tools.tools(cal)}
    ctx = ToolContext(run_id=None, principal="secretary", workspace=None)

    r = await tools["calendar.events"].invoke({}, ctx)
    assert r.is_error and "не подключён" in r.content  # not connected yet
    await connect(acct)

    r = await tools["calendar.create"].invoke(
        {"title": "Врач", "start": "2026-12-10T15:00", "location": "Поликлиника",
         "reminder_min": 30}, ctx)
    assert not r.is_error and "Врач" in r.content and "10.12.2026 15:00–16:00" in r.content
    ev = acct.fake.events["ev1"]
    assert ev["start"] == {"dateTime": "2026-12-10T15:00:00+03:00", "timeZone": TZ}
    assert ev["reminders"]["overrides"] == [{"method": "popup", "minutes": 30}]
    assert "attendees" not in ev
    assert acct.fake.api_calls[-1][2]["sendUpdates"] == "none"

    r = await tools["calendar.create"].invoke({"title": "Отпуск", "start": "2026-12-20",
                                               "end": "2026-12-22"}, ctx)
    assert acct.fake.events["ev2"]["end"] == {"date": "2026-12-23"}  # exclusive end
    assert "20.12.2026–22.12.2026 (весь день)" in r.content

    # move keeps the 1-hour duration
    r = await tools["calendar.update"].invoke({"event_id": "ev1",
                                               "start": "2026-12-11T09:30"}, ctx)
    assert "11.12.2026 09:30–10:30" in r.content, r.content
    r = await tools["calendar.update"].invoke({"event_id": "ev1", "end": "2026-12-11T12:00"},
                                              ctx)
    assert r.is_error

    r = await tools["calendar.events"].invoke({"from": "2026-12-01", "to": "2026-12-31",
                                               "query": "Врач"}, ctx)
    assert "ev1 | 11.12.2026 09:30–10:30 | Врач | место: Поликлиника" in r.content
    params = [p for m, p_, p in acct.fake.api_calls if m == "GET"][-1]
    assert params["singleEvents"] == "true" and params["timeMin"].startswith("2026-12-01T00:00")
    assert params["timeMax"].startswith("2027-01-01T00:00")  # "to" date is inclusive

    r = await tools["calendar.delete"].invoke({"event_id": "ev1"}, ctx)
    assert "удалено" in r.content and "ev1" not in acct.fake.events
    r = await tools["calendar.delete"].invoke({"event_id": "nope"}, ctx)
    assert r.is_error and "404" in r.content

    specs = {t.spec.id: t.spec for t in tools.values()}
    assert specs["calendar.events"].result_trust == "untrusted"
    assert int(specs["calendar.delete"].risk) == 3 and int(specs["calendar.create"].risk) == 2


async def test_today_lines(acct, monkeypatch):
    await connect(acct)
    cal = Calendar(acct)
    today = datetime.now(MSK).date()
    await cal.create("Созвон", datetime(today.year, today.month, today.day, 11, 0, tzinfo=MSK))
    await cal.create("День рождения мамы", today, all_day=True)
    lines = await cal.today_lines()
    assert "• 11:00 — Созвон" in lines and "• весь день — День рождения мамы" in lines


def test_merge_new_grants():
    defaults = {"x": 1, "grants": {"secretary": [{"pattern": "files.*"},
                                                 {"pattern": "calendar.*"}]}}
    # saved before calendar existed: calendar is added once
    stored = {"grants": {"secretary": [{"pattern": "files.*", "max_auto_risk": 0}]}}
    out = merge_new_grants(defaults, stored)
    assert [g["pattern"] for g in out["grants"]["secretary"]] == ["files.*", "calendar.*"]
    assert out["grants"]["secretary"][0]["max_auto_risk"] == 0  # admin's choice kept
    assert "secretary|calendar.*" in out["grants_seen"]
    # admin later removed calendar: not brought back
    removed = {"grants": {"secretary": [{"pattern": "files.*"}]},
               "grants_seen": out["grants_seen"]}
    assert [g["pattern"] for g in merge_new_grants(defaults, removed)["grants"]["secretary"]] \
        == ["files.*"]
    assert merge_new_grants(defaults, {"x": 2}) == {"x": 2, "grants": defaults["grants"]}
