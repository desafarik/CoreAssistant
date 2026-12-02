from urllib.parse import parse_qs, urlsplit

import httpx

from coreassistant.auth.tokens import create_device
from tests.test_google import CID, FakeGoogle


def use_fake_google(c) -> FakeGoogle:
    g = FakeGoogle()
    c.app.state.core.google.transport = httpx.MockTransport(g)
    return g


def test_google_admin_flow(client):
    c = client
    g = use_fake_google(c)
    assert c.get("/api/v1/admin/google").json()["configured"] is False
    r = c.put("/api/v1/admin/google/client", json={"client_id": "nope-nope-nope",
                                                   "client_secret": "sec-1"})
    assert r.status_code == 422
    r = c.put("/api/v1/admin/google/client", json={"client_id": CID, "client_secret": "sec-1"})
    assert r.status_code == 200 and r.json()["configured"] and "client_secret" not in r.text

    # sign-in must start from the server's own machine (loopback redirect)
    assert c.post("/api/v1/admin/google/auth-url").status_code == 409
    r = c.post("http://127.0.0.1/api/v1/admin/google/auth-url")
    assert r.status_code == 200
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["url"]).query).items()}
    assert q["redirect_uri"] == "http://127.0.0.1/api/v1/integrations/google/callback"

    # the callback needs no token, but a forged state is refused
    anon = {"Authorization": ""}
    bad = c.get("/api/v1/integrations/google/callback?state=forged&code=good-code",
                headers=anon)
    assert bad.status_code == 400 and "недействительна" in bad.text
    ok = c.get(f"/api/v1/integrations/google/callback?state={q['state']}&code=good-code",
               headers=anon)
    assert ok.status_code == 200 and "me@example.com" in ok.text
    assert "default-src 'none'" in ok.headers["content-security-policy"]
    st = c.get("/api/v1/admin/google").json()
    assert st["connected"] and st["email"] == "me@example.com"

    t = c.post("/api/v1/admin/google/test").json()
    assert t == {"ok": True, "events_7d": 0, "next": [], "mail": None}
    assert c.get("/api/v1/admin/google").json()["features"] == {"calendar": True, "mail": False}

    # the digest shows today's events
    core = c.app.state.core
    from datetime import datetime

    from coreassistant.integrations.google import Calendar
    cal = Calendar(core.google)
    now = datetime.now(cal.zone())
    c.portal.call(lambda: cal.create("Стоматолог", now.replace(hour=23, minute=0)))
    c.post("/api/v1/admin/digest/send")
    [d] = [n for n in c.get("/api/v1/notifications").json()["items"] if n["kind"] == "digest"]
    assert "В календаре сегодня:" in d["body"] and "23:00 — Стоматолог" in d["body"]

    audit = c.get("/api/v1/admin/audit").json()
    kinds = [e["kind"] for e in (audit if isinstance(audit, list) else audit["items"])]
    assert "google" in kinds
    assert c.delete("/api/v1/admin/google/connection").json()["connected"] is False
    assert g.revoked
    assert c.delete("/api/v1/admin/google/client").json()["configured"] is False


def test_google_is_admin_only(client):
    c = client
    token = c.portal.call(create_device, c.app.state.core.sessions, "phone", "user")[1]
    h = {"Authorization": f"Bearer {token}"}
    assert c.get("/api/v1/admin/google", headers=h).status_code == 403
    assert c.put("/api/v1/admin/google/client", headers=h,
                 json={"client_id": CID, "client_secret": "sec-1"}).status_code == 403


def test_calendar_tools_registered_and_granted(client):
    core = client.app.state.core
    assert {"calendar.events", "calendar.create", "calendar.update",
            "calendar.delete"} <= set(core.hub._by_id)
    policy = core.manager.runtime.policy
    from coreassistant.tools.spec import Risk, ToolSpec
    spec = ToolSpec(id="calendar.create", title="t", description="d", risk=Risk.REVERSIBLE)
    assert policy.evaluate("secretary", spec, tainted=False).decision == "allow"
    assert policy.evaluate("secretary", spec, tainted=True).decision == "needs_approval"
    assert policy.evaluate("automation:x", spec, tainted=False).decision == "deny"
