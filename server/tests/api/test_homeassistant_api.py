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
    assert t["entities"] == 7 and t["areas"] == ["Кухня", "Спальня"]
    tools = {x["id"] for x in client.get("/api/v1/admin/tools").json()["tools"]}
    assert {"ha.devices", "ha.control", "ha.action"} <= tools
    assert client.delete("/api/v1/admin/homeassistant").json()["connected"] is False
