from sqlalchemy import select

from coreassistant.db.models import LLMCall, Secret
from tests.api.conftest import send, wait_run


def new_chat(client) -> str:
    return client.post("/api/v1/chats", json={}).json()["id"]


def user_headers(client) -> dict:
    created = client.post("/api/v1/admin/devices", json={"name": "phone", "role": "user"})
    assert created.status_code == 201
    return {"Authorization": f"Bearer {created.json()['token']}"}


def test_me_and_admin_only(client):
    me = client.get("/api/v1/me").json()
    assert me["role"] == "admin" and me["kill_switch"] is False
    user = user_headers(client)
    assert client.get("/api/v1/me", headers=user).json()["role"] == "user"
    for path in ("/api/v1/admin/config", "/api/v1/admin/stats", "/api/v1/admin/system",
                 "/api/v1/admin/devices", "/api/v1/admin/runs", "/api/v1/admin/tools"):
        assert client.get(path, headers=user).status_code == 403, path
        assert client.get(path).status_code == 200, path
    # users keep client functions
    assert client.get("/api/v1/chats", headers=user).status_code == 200


def test_config_validation(client):
    bad = [{"nope": 1}, {"timezone": "Mars/Base"}, {"llm_roles": {"summarize": {"models": ["x"]}}},
           {"daily_budget_usd": -1}, {"llm_roles": {"chat": {"models": []}}}]
    for patch in bad:
        assert client.put("/api/v1/admin/config", json=patch).status_code == 422, patch


def test_config_applies_live(client, llm):
    resp = client.put("/api/v1/admin/config", json={
        "custom_instructions": "Обращайся ко мне на «ты».",
        "disabled_tools": ["web.search"],
        "run_max_iterations": 2,
        "llm_roles": {"chat": {"models": ["other/model"], "temperature": 0.1}},
    })
    assert resp.status_code == 200, resp.text
    run = wait_run(client, send(client, new_chat(client), "привет")["run_id"])
    assert run["status"] == "succeeded"
    req = llm.requests[-1]
    assert req["model"] == "other/model" and req["temperature"] == 0.1
    assert "Обращайся ко мне на «ты»." in req["messages"][0]["content"]
    names = {t["function"]["name"] for t in req["tools"]}
    assert "web__search" not in names and "web__fetch" in names
    tools = client.get("/api/v1/admin/tools").json()["tools"]
    assert next(t for t in tools if t["id"] == "web.search")["access"]["secretary"] == "disabled"

    # survives reload from DB and can be reset to defaults
    core = client.app.state.core
    assert client.portal.call(core.config.load).custom_instructions.startswith("Обращайся")
    reset = client.post("/api/v1/admin/config/reset").json()
    assert reset["config"]["custom_instructions"] == "" and reset["config"]["disabled_tools"] == []


def test_kill_switch(client, llm):
    chat = new_chat(client)
    assert client.post("/api/v1/admin/kill-switch", json={"engaged": True}).status_code == 200
    assert client.get("/api/v1/me").json()["kill_switch"] is True
    resp = client.post(f"/api/v1/chats/{chat}/messages", json={"text": "x"})
    assert resp.status_code == 423
    client.post("/api/v1/admin/kill-switch", json={"engaged": False})
    assert wait_run(client, send(client, chat, "x")["run_id"])["status"] == "succeeded"


def test_kill_switch_cancels_active_run(client, llm):
    llm.script = [("slow", 5)]
    acc = send(client, new_chat(client), "долго")
    import time
    for _ in range(100):
        if client.get(f"/api/v1/runs/{acc['run_id']}").json()["status"] == "running":
            break
        time.sleep(0.05)
    out = client.post("/api/v1/admin/kill-switch", json={"engaged": True}).json()
    assert out["cancelled_runs"] == 1
    assert wait_run(client, acc["run_id"])["status"] == "cancelled"
    client.post("/api/v1/admin/kill-switch", json={"engaged": False})


def test_api_key_is_encrypted_and_checked(client):
    assert client.get("/api/v1/admin/llm/key").json()["source"] == "none"
    assert client.post("/api/v1/admin/llm/key/check").json()["ok"] is False

    st = client.put("/api/v1/admin/llm/key", json={"api_key": "sk-or-test-1234"}).json()
    assert st["source"] == "panel" and st["panel"]["hint"] == "1234"
    core = client.app.state.core

    async def stored():
        async with core.sessions() as s:
            return (await s.execute(select(Secret))).scalar_one()

    row = client.portal.call(stored)
    assert "sk-or-test" not in row.ciphertext  # encrypted at rest
    assert core.secrets.key_file.exists()
    check = client.post("/api/v1/admin/llm/key/check").json()
    assert check == {"ok": True, "label": "test", "limit": 10, "usage": 1.5,
                     "limit_remaining": 8.5, "is_free_tier": None}

    assert client.delete("/api/v1/admin/llm/key").json()["source"] == "none"


def test_catalog_and_role_test(client):
    cat = client.get("/api/v1/admin/llm/catalog").json()
    assert cat["items"][0]["id"] == "fake/model" and cat["items"][0]["price_in"] == 1.0
    res = client.post("/api/v1/admin/llm/test", json={"role": "chat"}).json()
    assert res["ok"] is True and res["content"] == "ok" and res["model"] == "fake/model"


def test_devices_lifecycle(client):
    user = user_headers(client)
    devices = client.get("/api/v1/admin/devices").json()
    assert {d["role"] for d in devices} == {"admin", "user"}
    user_id = next(d["id"] for d in devices if d["role"] == "user")
    assert client.post(f"/api/v1/admin/devices/{user_id}/revoke").json()["revoked"] is True
    assert client.get("/api/v1/me", headers=user).status_code == 401
    admin_id = next(d["id"] for d in devices if d["role"] == "admin")
    assert client.post(f"/api/v1/admin/devices/{admin_id}/revoke").status_code == 409


def test_stats_runs_and_system(client, llm):
    llm.script = [("tool", "files__list", {}), ("text", "готово")]
    chat = new_chat(client)
    wait_run(client, send(client, chat, "покажи файлы")["run_id"])
    llm.script = [("error", 503)]
    wait_run(client, send(client, chat, "упади")["run_id"])

    st = client.get("/api/v1/admin/stats?days=7").json()
    t = st["totals"]
    assert t["llm_calls"] == 3 and t["llm_errors"] == 1 and t["runs"] == 2
    assert st["runs_by_status"] == {"succeeded": 1, "failed": 1}
    assert len(st["series"]) == 7 and st["series"][-1]["llm_calls"] == 3
    assert st["tools"][0]["tool"] == "files.list" and st["tools"][0]["done"] == 1
    assert st["by_model"][0]["model"] == "fake/model"
    assert any("503" in e["message"] for e in st["recent_errors"])

    runs = client.get("/api/v1/admin/runs").json()
    assert len(runs) == 2 and runs[0]["chat_title"] == "покажи файлы"
    assert [r["id"] for r in client.get("/api/v1/admin/runs?status=failed").json()] == \
        [runs[0]["id"]]

    sysinfo = client.get("/api/v1/admin/system").json()
    assert sysinfo["db"]["ok"] and sysinfo["db"]["counts"]["runs"] == 2
    assert sysinfo["kill_switch"] is False and sysinfo["llm_key"]["source"] == "none"


def test_rename_and_delete_chat_keeps_costs(client):
    chat = new_chat(client)
    wait_run(client, send(client, chat, "x")["run_id"])
    assert client.patch(f"/api/v1/chats/{chat}", json={"title": "Мой чат"}).json()["title"] == \
        "Мой чат"
    assert client.delete(f"/api/v1/chats/{chat}").status_code == 204
    assert client.get(f"/api/v1/chats/{chat}/messages").status_code == 404
    core = client.app.state.core

    async def calls():
        async with core.sessions() as s:
            return len((await s.execute(select(LLMCall))).scalars().all())

    assert client.portal.call(calls) == 1  # spend history is not erased
    assert client.get("/api/v1/usage").json()["today_cost_usd"] > 0
