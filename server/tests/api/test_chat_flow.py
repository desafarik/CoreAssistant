import time
import uuid

from tests.api.conftest import send, wait_run


def new_chat(client) -> str:
    resp = client.post("/api/v1/chats", json={})
    assert resp.status_code == 201
    return resp.json()["id"]


def test_requires_device_token(client):
    del client.headers["Authorization"]
    assert client.get("/api/v1/chats").status_code == 401
    client.headers["Authorization"] = "Bearer wrong"
    assert client.get("/api/v1/chats").status_code == 401


def test_tool_call_then_answer(client, llm, settings):
    llm.script = [("tool", "files__write", {"path": "todo.md", "content": "- молоко"}),
                  ("text", "Записал список в todo.md.")]
    chat = new_chat(client)
    acc = send(client, chat, "Запиши список покупок: молоко")
    run = wait_run(client, acc["run_id"])

    assert run["status"] == "succeeded", run
    assert (settings.resolved_workspace() / "todo.md").read_text(encoding="utf-8") == "- молоко"
    assert [s["kind"] for s in run["steps"]] == ["llm", "tool", "llm"]
    assert run["usage"]["llm_calls"] == 2 and run["usage"]["cost_usd"] > 0

    msgs = client.get(f"/api/v1/chats/{chat}/messages").json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "Записал список в todo.md."
    assert msgs[1]["meta"]["tool_calls"] == [{"tool": "files.write", "status": "done"}]

    # tool schemas are sent, tool result goes back in the second request
    assert {t["function"]["name"] for t in llm.requests[0]["tools"]} >= {"files__write",
                                                                          "web__search"}
    tool_msg = llm.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "Создан файл" in tool_msg["content"]
    # chat title derived from the first message
    assert client.get("/api/v1/chats").json()[0]["title"] == "Запиши список покупок: молоко"

    events = client.get(f"/api/v1/runs/{acc['run_id']}/events").json()
    types = [e["type"] for e in events]
    assert types[0] == "run_started" and types[-1] == "run_finished"
    assert [e["data"]["status"] for e in events if e["type"] == "tool_call"] == ["started", "done"]
    assert "".join(e["data"]["text"] for e in events if e["type"] == "token").endswith(
        "Записал список в todo.md.")
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs)

    usage = client.get("/api/v1/usage").json()
    assert usage["items"][0]["calls"] == 2 and usage["today_cost_usd"] > 0


def test_idempotent_client_msg_id(client):
    chat = new_chat(client)
    a = send(client, chat, "привет", client_msg_id="m-1")
    b = send(client, chat, "привет", client_msg_id="m-1")
    assert a["run_id"] == b["run_id"] and b["duplicate"] is True
    wait_run(client, a["run_id"])
    assert len(client.get(f"/api/v1/chats/{chat}/messages").json()) == 2


def test_unknown_chat_404(client):
    resp = client.post(f"/api/v1/chats/{uuid.uuid4()}/messages", json={"text": "x"})
    assert resp.status_code == 404


def test_iteration_limit_forces_final_answer(client, llm):
    llm.script = [("tool", "files__list", {})] * 4 + [("text", "Итог по собранному.")]
    chat = new_chat(client)
    run = wait_run(client, send(client, chat, "зациклись")["run_id"])
    assert run["status"] == "succeeded"
    assert len(llm.requests) == 5  # 4 iterations + forced final
    assert "tools" not in llm.requests[-1]
    assert "Лимит шагов" in llm.requests[-1]["messages"][-1]["content"]
    assert client.get(f"/api/v1/chats/{chat}/messages").json()[-1]["content"] == \
        "Итог по собранному."


def test_run_budget_stops_run(make_client, llm):
    client = make_client(run_budget_usd=0.0015)  # one fake call costs 0.002
    llm.script = [("tool", "files__list", {}), ("text", "не должно дойти")]
    chat = new_chat(client)
    run = wait_run(client, send(client, chat, "дорогой запрос")["run_id"])
    assert run["status"] == "failed" and "Лимит расходов" in run["error"]
    assert len(llm.requests) == 1


def test_cancel_keeps_partial_answer(client, llm):
    llm.script = [("slow", 5)]
    chat = new_chat(client)
    acc = send(client, chat, "долгий ответ")
    for _ in range(100):  # wait until the first token is out
        if any(e["type"] == "token" for e in
               client.get(f"/api/v1/runs/{acc['run_id']}/events").json()):
            break
        time.sleep(0.05)
    assert client.post(f"/api/v1/runs/{acc['run_id']}/cancel").json() == {"cancelled": True}
    run = wait_run(client, acc["run_id"])
    assert run["status"] == "cancelled"
    last = client.get(f"/api/v1/chats/{chat}/messages").json()[-1]
    assert last["content"] == "Начинаю…" and last["meta"]["interrupted"] == "cancelled"


def test_llm_failure_marks_run_failed(client, llm):
    llm.script = [("error", 503)]
    chat = new_chat(client)
    run = wait_run(client, send(client, chat, "x")["run_id"])
    assert run["status"] == "failed" and "503" in run["error"]
