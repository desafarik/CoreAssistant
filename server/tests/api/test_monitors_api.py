from coreassistant.auth.tokens import create_device

URL = "https://shop.example/item"


def test_monitors_admin_flow(client):
    c = client
    svc = c.app.state.core.monitors
    html = {"v": "<p>Цена 12 000 ₽</p>"}

    async def fake_fetch(url):
        return url, html["v"]

    svc.fetch_page = fake_fetch
    assert c.get("/api/v1/admin/monitors").json() == []
    bad = c.post("/api/v1/admin/monitors", json={"kind": "page", "config": {"url": "x"}})
    assert bad.status_code == 422 and "http" in bad.json()["detail"]
    assert c.post("/api/v1/admin/monitors", json={"kind": "page", "config": {"url": URL},
                                                  "interval_min": 5}).status_code == 422

    r = c.post("/api/v1/admin/monitors", json={"kind": "page", "title": "Товар",
                                               "config": {"url": URL}})
    assert r.status_code == 201
    mid = r.json()["id"]
    r = c.post(f"/api/v1/admin/monitors/{mid}/check")
    assert r.status_code == 200 and r.json()["result"]["status"] in ("baseline", "unchanged")
    html["v"] = "<p>Цена 9 900 ₽</p>"
    r = c.post(f"/api/v1/admin/monitors/{mid}/check").json()
    assert r["result"] == {"status": "notified", "notified": True, "llm_calls": 0}
    assert "9 900" in r["monitor"]["preview"]

    r = c.patch(f"/api/v1/admin/monitors/{mid}", json={"enabled": False, "interval_min": 120})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert r.json()["next_check_at"] is None
    [item] = c.get("/api/v1/admin/monitors").json()
    assert item["interval_min"] == 120

    missing = "00000000-0000-0000-0000-000000000000"
    assert c.patch(f"/api/v1/admin/monitors/{missing}", json={}).status_code == 404
    assert c.post(f"/api/v1/admin/monitors/{missing}/check").status_code == 404
    assert c.delete(f"/api/v1/admin/monitors/{mid}").status_code == 204
    assert c.delete(f"/api/v1/admin/monitors/{mid}").status_code == 404


def test_monitors_need_admin(client):
    core = client.app.state.core
    token = client.portal.call(create_device, core.sessions, "phone", "user")[1]
    r = client.get("/api/v1/admin/monitors", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
