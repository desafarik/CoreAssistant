import uuid

import pytest
from starlette.websockets import WebSocketDisconnect

from coreassistant.db.models import Run
from tests.api.conftest import send, wait_run


def test_ws_rejects_bad_token(client):
    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "auth", "token": "nope"})
        with pytest.raises(WebSocketDisconnect) as ei:
            ws.receive_json()
    assert ei.value.code == 4401


def test_ws_replay_then_live(client, llm):
    chat = client.post("/api/v1/chats", json={}).json()["id"]
    first = send(client, chat, "первый")
    wait_run(client, first["run_id"])

    with client.websocket_connect("/ws/session") as ws:
        ws.send_json({"type": "auth", "token": client.token})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["last_seq"] > 0

        # catch up everything from the start (as after a reconnect)
        ws.send_json({"type": "subscribe", "after_seq": 0})
        replayed = []
        while True:
            ev = ws.receive_json()
            replayed.append(ev)
            if ev["type"] == "run_finished":
                break
        assert replayed[0]["type"] == "run_started"
        assert replayed[-1]["seq"] == ready["last_seq"]

        # live events of a new run arrive on the same socket, in order, without gaps
        llm.script = [("text", "второй ответ")]
        second = send(client, chat, "второй")
        live = []
        while True:
            ev = ws.receive_json()
            live.append(ev)
            if ev["type"] == "run_finished":
                break
        assert {e["run_id"] for e in live} == {second["run_id"]}
        assert live[0]["seq"] == ready["last_seq"] + 1
        assert [e["seq"] for e in live] == list(range(live[0]["seq"], live[-1]["seq"] + 1))
        assert "".join(e["data"]["text"] for e in live if e["type"] == "token") == "второй ответ"

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_recover_marks_interrupted_runs(client):
    core = client.app.state.core

    async def scenario():
        chat_resp = None
        async with core.sessions.begin() as s:
            run = Run(id=uuid.uuid4(), principal="secretary", status="running")
            s.add(run)
            chat_resp = run.id
        n = await core.manager.recover()
        async with core.sessions() as s:
            return n, (await s.get(Run, chat_resp))

    n, run = client.portal.call(scenario)
    assert n == 1 and run.status == "failed" and "перезапуском" in run.error
