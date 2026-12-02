import time
from datetime import UTC, datetime, timedelta

import pytest

from tests.api.conftest import send, wait_run


@pytest.fixture
def tclient(make_client):
    return make_client(worker_tick_s=0.2)


def wait_for(fn, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (v := fn()):
            return v
        time.sleep(0.05)
    raise AssertionError("condition not met")


def notifications(c, kind=None):
    items = c.get("/api/v1/notifications").json()["items"]
    return [n for n in items if kind is None or n["kind"] == kind]


def test_task_crud_and_reminder(tclient):
    c = tclient
    soon = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    t = c.post("/api/v1/tasks", json={"title": "Позвонить маме", "remind_at": soon,
                                      "project": "Семья", "priority": 1})
    assert t.status_code == 201, t.text
    t = t.json()
    assert t["project"] == "Семья" and t["status"] == "planned"

    n = wait_for(lambda: notifications(c, "reminder"))
    assert n[0]["title"] == "Напоминание: Позвонить маме" and n[0]["link"] == "#tasks"
    assert c.get("/api/v1/notifications").json()["unread"] >= 1
    task = c.get("/api/v1/tasks").json()[0]
    assert task["reminded_at"]

    summary = c.get("/api/v1/tasks/summary").json()
    assert summary["open"] == 1 and summary["projects"][0]["name"] == "Семья"

    p = c.patch(f"/api/v1/tasks/{t['id']}", json={"status": "done"}).json()
    assert p["status"] == "done" and p["done_at"]
    assert c.get("/api/v1/tasks").json() == []
    assert len(c.get("/api/v1/tasks", params={"status": "done"}).json()) == 1
    assert c.patch("/api/v1/tasks/00000000-0000-0000-0000-000000000001",
                   json={"status": "done"}).status_code == 404

    assert c.post("/api/v1/notifications/read", json={}).json()["unread"] == 0


def test_assistant_creates_task_from_chat(tclient):
    c = tclient
    c.llm.script = [("tool", "tasks__create", {"title": "Оплатить интернет",
                                               "remind_at": "2026-12-05T10:00",
                                               "due": "2026-12-06"}),
                    ("text", "Записал.")]
    chat = c.post("/api/v1/chats", json={}).json()["id"]
    run = wait_run(c, send(c, chat, "напомни 5 декабря в 10 оплатить интернет")["run_id"])
    assert run["status"] == "succeeded"
    [t] = c.get("/api/v1/tasks").json()
    assert t["title"] == "Оплатить интернет" and t["origin"] == "chat"
    assert t["source_chat_id"] == chat
    # local time (Europe/Moscow, UTC+3) -> stored as UTC
    assert t["remind_at"].startswith("2026-12-05T07:00")
    assert t["due_at"].startswith("2026-12-06T20:59")

    # the same request again: the tool reports the duplicate instead of creating it
    c.llm.script = [("tool", "tasks__create", {"title": "Оплатить интернет"}),
                    ("text", "Уже есть.")]
    wait_run(c, send(c, chat, "запиши оплатить интернет")["run_id"])
    assert len(c.get("/api/v1/tasks").json()) == 1
    tool_result = c.llm.requests[-1]["messages"][-1]["content"]
    assert "уже есть" in tool_result


def test_automation_run_and_notify_on_change(tclient):
    c = tclient
    bad = c.post("/api/v1/admin/automations", json={
        "title": "x", "instruction": "проверить что-то",
        "schedule": {"type": "daily", "time": "25:00"}})
    assert bad.status_code == 422
    a = c.post("/api/v1/admin/automations", json={
        "title": "Курс", "instruction": "Пришли курс доллара",
        "schedule": {"type": "daily", "time": "09:00"}, "notify": "on_change"})
    assert a.status_code == 201, a.text
    a = a.json()
    assert a["schedule_text"] and a["next_run_at"] and a["enabled"]

    c.llm.default = ("text", "Курс 100 ₽")
    c.post(f"/api/v1/admin/automations/{a['id']}/run")
    n = wait_for(lambda: notifications(c, "automation"))
    assert n[0]["title"] == "Курс" and "100" in n[0]["body"]
    item = wait_for(lambda: [x for x in c.get("/api/v1/admin/automations").json()
                             if x["last_status"] == "succeeded"])[0]
    runs = c.get("/api/v1/admin/runs").json()
    runs = runs["items"] if isinstance(runs, dict) else runs
    assert any(r.get("principal") == f"automation:{a['id']}" for r in runs)

    # same result again -> no new notification (on_change)
    c.post(f"/api/v1/admin/automations/{a['id']}/run")
    wait_for(lambda: len([j for j in c.get("/api/v1/admin/jobs").json()
                          if j["kind"] == "automation" and j["status"] == "done"]) == 2)
    assert len(notifications(c, "automation")) == 1
    # automation chats are excluded from the chat list for memory but visible as history
    assert item["chat_id"]

    # disabling removes the schedule; deleting removes the automation
    off = c.patch(f"/api/v1/admin/automations/{a['id']}", json={"enabled": False}).json()
    assert off["enabled"] is False and off["next_run_at"] is None
    assert c.delete(f"/api/v1/admin/automations/{a['id']}").status_code == 204
    assert c.get("/api/v1/admin/automations").json() == []


def test_digest_and_intents_api(tclient):
    c = tclient
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    c.post("/api/v1/tasks", json={"title": "Сдать отчёт", "due_at": past})
    core = c.app.state.core
    it = c.portal.call(lambda: core.tasks.add_intent(
        kind="task", title="Разобрать гараж", quote="разобрать гараж", confidence=0.7))
    assert c.get("/api/v1/tasks/summary").json()["suggested"] == 1
    r = c.post(f"/api/v1/intents/{it.id}", json={"action": "accept", "title": "Разобрать гараж"})
    assert r.json()["status"] == "accepted"
    assert {t["title"] for t in c.get("/api/v1/tasks").json()} == {"Сдать отчёт", "Разобрать гараж"}

    c.post("/api/v1/admin/digest/send")
    [d] = notifications(c, "digest")
    assert "просрочено 1" in d["title"] and "Сдать отчёт" in d["body"]


def test_digest_schedule_follows_config(tclient):
    c = tclient
    assert c.put("/api/v1/admin/config", json={"digest_time": "07:45"}).status_code == 200
    core = c.app.state.core

    async def sched():
        from sqlalchemy import select

        from coreassistant.db.models import Schedule
        async with core.sessions() as s:
            return await s.scalar(select(Schedule).where(Schedule.kind == "digest"))

    assert c.portal.call(sched).spec == {"type": "daily", "time": "07:45"}
    c.put("/api/v1/admin/config", json={"digest_enabled": False})
    assert c.portal.call(sched) is None


def test_user_role_cannot_manage_automations(tclient):
    from coreassistant.auth.tokens import create_device
    c = tclient
    token = c.portal.call(lambda: create_device(c.app.state.core.sessions, "phone", role="user"))[1]
    h = {"Authorization": f"Bearer {token}"}
    assert c.get("/api/v1/admin/automations", headers=h).status_code == 403
    assert c.get("/api/v1/tasks", headers=h).status_code == 200
