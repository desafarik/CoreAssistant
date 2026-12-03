import httpx

from tests.test_homeassistant import TOKEN, URL, FakeHA


def test_admin_api(client):
    fake = FakeHA()
    client.app.state.core.home.transport = httpx.MockTransport(fake)
    assert client.get("/api/v1/admin/homeassistant").json()["connected"] is False
    r = client.put("/api/v1/admin/homeassistant", json={"url": URL, "token": "w" * 40})
    assert r.status_code == 502 and "401" in r.json()["detail"]
    r = client.put("/api/v1/admin/homeassistant", json={"url": URL, "token": TOKEN})
    assert r.status_code == 200 and r.json()["connected"] and TOKEN not in r.text
    t = client.post("/api/v1/admin/homeassistant/test").json()
    assert t["entities"] == 8 and t["areas"] == ["Кухня", "Спальня"]
    tools = {x["id"] for x in client.get("/api/v1/admin/tools").json()["tools"]}
    assert {"ha.devices", "ha.control", "ha.action"} <= tools
    assert client.delete("/api/v1/admin/homeassistant").json()["connected"] is False


def test_automation_precheck_in_approval_flow(client, llm):
    from tests.api.conftest import send, wait_run
    from tests.api.test_approvals import new_chat, statuses, wait_pending
    from tests.test_homeassistant import GOOD

    fake = FakeHA()
    client.app.state.core.home.transport = httpx.MockTransport(fake)
    client.put("/api/v1/admin/homeassistant", json={"url": URL, "token": TOKEN})
    bad = {**GOOD, "actions": [{"action": "light.turn_on",
                                "target": {"entity_id": "light.ghost"}}]}
    llm.script = [("tool", "ha__automation_save", {"config": bad}),
                  ("tool", "ha__automation_save", {"config": GOOD}),
                  ("text", "Готово.")]
    acc = send(client, new_chat(client), "сделай автоматизацию")
    ap = wait_pending(client)  # only the second, valid call reaches the user
    assert ap["tool_id"] == "ha.automation_save"
    assert "🤖 Создать автоматизацию «🤖 Свет в спальне вечером»" in ap["reason"]
    assert "light.bedroom — Спальня люстра" in ap["reason"] and "triggers:" in ap["reason"]
    assert "light.ghost" in llm.requests[1]["messages"][-1]["content"]
    assert "пользователя не спрашивали" in llm.requests[1]["messages"][-1]["content"]
    client.post(f"/api/v1/approvals/{ap['id']}", json={"decision": "approve"})
    assert wait_run(client, acc["run_id"])["status"] == "succeeded"
    assert statuses(client, acc["run_id"]) == ["started", "failed", "started",
                                               "awaiting_approval", "started", "done"]
    assert [a for a in fake.automations if a.startswith("ca_")]
