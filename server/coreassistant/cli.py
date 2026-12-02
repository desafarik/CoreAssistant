"""Command line tools.

  python -m coreassistant.cli create-device "Мой телефон"
      Creates a device token (printed once; only its hash is stored).

  python -m coreassistant.cli chat --url http://127.0.0.1:8000 --token ca_...
      Minimal debug client: REST to send messages, /ws/session to stream the answer.
      Token can also come from the CA_TOKEN environment variable.
"""

import argparse
import asyncio
import json
import os
import sys
import uuid

import httpx

from coreassistant.auth.tokens import create_device
from coreassistant.config import get_settings
from coreassistant.db.engine import make_engine, make_sessionmaker


async def _create_device(name: str, role: str) -> None:
    engine = make_engine(get_settings().database_url)
    try:
        device, token = await create_device(make_sessionmaker(engine), name, role)
    finally:
        await engine.dispose()
    print(f"device_id: {device.id}  role: {device.role}")
    print(f"token:     {token}")
    print("Сохраните токен — повторно его показать нельзя.")


TOOL_MARK = {"started": "…", "done": "✓", "failed": "✗", "denied": "⛔",
             "needs_approval": "⚠ требует подтверждения"}


async def _chat(url: str, token: str, chat_id: str | None) -> None:
    import websockets

    url = url.rstrip("/")
    headers = {"Authorization": f"Bearer {token}"}
    ws_url = url.replace("http", "ws", 1) + "/ws/session"
    async with httpx.AsyncClient(base_url=url, headers=headers, timeout=30) as http:
        if not chat_id:
            resp = await http.post("/api/v1/chats", json={})
            resp.raise_for_status()
            chat_id = resp.json()["id"]
        print(f"chat: {chat_id}  (пустая строка или Ctrl+C — выход, /cancel во время ответа "
              "не поддерживается в этом клиенте)")

        async with websockets.connect(ws_url) as ws:
            await ws.send(json.dumps({"type": "auth", "token": token}))
            ready = json.loads(await ws.recv())
            await ws.send(json.dumps({"type": "subscribe", "after_seq": ready["last_seq"]}))
            while True:
                try:
                    text = await asyncio.to_thread(input, "\nвы> ")
                except (EOFError, KeyboardInterrupt):
                    return
                if not text.strip():
                    return
                resp = await http.post(f"/api/v1/chats/{chat_id}/messages",
                                       json={"text": text, "client_msg_id": str(uuid.uuid4())})
                resp.raise_for_status()
                run_id = resp.json()["run_id"]
                print("ассистент> ", end="", flush=True)
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("run_id") != run_id:
                        continue
                    kind, data = ev["type"], ev.get("data", {})
                    if kind == "token":
                        print(data["text"], end="", flush=True)
                    elif kind == "tool_call":
                        mark = TOOL_MARK.get(data["status"], data["status"])
                        print(f"\n  [{data['tool']} {mark}]", flush=True)
                    elif kind == "error":
                        print(f"\n  [ошибка] {data['message']}", flush=True)
                    elif kind == "run_finished":
                        u = data.get("usage", {})
                        print(f"\n  [{data['status']} · {u.get('llm_calls', 0)} вызова LLM · "
                              f"${u.get('cost_usd', 0):.4f}]")
                        break


def main(argv: list[str] | None = None) -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="coreassistant")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("create-device", help="create a device token")
    d.add_argument("name")
    d.add_argument("--role", choices=["admin", "user"], default="admin")
    c = sub.add_parser("chat", help="interactive debug chat")
    c.add_argument("--url", default="http://127.0.0.1:8000")
    c.add_argument("--token", default=os.environ.get("CA_TOKEN"))
    c.add_argument("--chat-id")
    args = p.parse_args(argv)

    if args.cmd == "create-device":
        asyncio.run(_create_device(args.name, args.role))
    elif args.cmd == "chat":
        if not args.token:
            p.error("--token or CA_TOKEN is required")
        asyncio.run(_chat(args.url, args.token, args.chat_id))


if __name__ == "__main__":
    main()
