"""WebSocket /ws/session — live run events with catch-up by ``seq``.

Protocol (JSON text frames):
  client -> {"type": "auth", "token": "..."}            first frame, within 10 s
  server -> {"type": "ready", "last_seq": N}
  client -> {"type": "subscribe", "after_seq": K}        replay K+1..N, then live events
  client -> {"type": "cancel_run", "run_id": "..."}
  client -> {"type": "ping"}                              server -> {"type": "pong"}
  server -> {"seq", "ts", "run_id", "chat_id", "type", "data"}   run events

The token goes in a frame rather than the URL so it never lands in access logs.
"""

import asyncio
import contextlib
import json
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select

from coreassistant.api.state import AppState
from coreassistant.auth.tokens import authenticate
from coreassistant.db.models import RunEvent
from coreassistant.events.bus import RESYNC

router = APIRouter()

AUTH_TIMEOUT_S = 10


@router.websocket("/ws/session")
async def session_ws(ws: WebSocket) -> None:
    state: AppState = ws.app.state.core
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), AUTH_TIMEOUT_S)
    except (TimeoutError, ValueError, WebSocketDisconnect):
        await _close(ws, 4401, "auth required")
        return
    if first.get("type") != "auth" or not await authenticate(state.sessions, first.get("token")):
        await _close(ws, 4401, "invalid token")
        return

    async with state.sessions() as s:
        last_seq = int(await s.scalar(select(func.coalesce(func.max(RunEvent.seq), 0))))
    await ws.send_json({"type": "ready", "last_seq": last_seq})

    async with state.bus.subscribe() as queue:
        sent_seq: int | None = None  # None until the client subscribes

        async def replay(after: int) -> int:
            cursor = after
            while True:
                batch = await state.store.events_after(cursor, limit=1000)
                for ev in batch:
                    await ws.send_json(ev)
                    cursor = ev["seq"]
                if len(batch) < 1000:
                    return cursor

        async def pump_live() -> None:
            nonlocal sent_seq
            while True:
                ev = await queue.get()
                if sent_seq is None:
                    continue
                if ev is RESYNC or ev.get("type") == "_resync":
                    sent_seq = await replay(sent_seq)
                    continue
                if ev["seq"] <= sent_seq:
                    continue  # already delivered by replay
                await ws.send_json(ev)
                sent_seq = ev["seq"]

        live = asyncio.create_task(pump_live())
        try:
            while True:
                msg = await ws.receive_text()
                try:
                    data = json.loads(msg)
                except json.JSONDecodeError:
                    await ws.send_json({"type": "error", "message": "invalid JSON"})
                    continue
                kind = data.get("type")
                if kind == "subscribe":
                    after = max(0, int(data.get("after_seq") or 0))
                    # Subscribed to the bus before replaying: nothing falls in between,
                    # duplicates are filtered by seq in pump_live.
                    sent_seq = await replay(after)
                elif kind == "cancel_run":
                    try:
                        run_id = uuid.UUID(str(data.get("run_id")))
                    except ValueError:
                        await ws.send_json({"type": "error", "message": "bad run_id"})
                        continue
                    ok = await state.manager.cancel(run_id)
                    await ws.send_json({"type": "cancel_result", "run_id": str(run_id),
                                        "cancelled": ok})
                elif kind == "ping":
                    await ws.send_json({"type": "pong"})
                else:
                    await ws.send_json({"type": "error", "message": f"unknown type: {kind}"})
        except WebSocketDisconnect:
            pass
        finally:
            live.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await live


async def _close(ws: WebSocket, code: int, reason: str) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)
