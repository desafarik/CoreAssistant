"""MCP tool provider (official Python SDK 2.x).

Each enabled server gets a long-lived connection task that owns the transport and
the ClientSession; tools are registered in the Tool Hub as ``mcp.<slug>.<tool>``.
Results are always untrusted (third-party content -> taint). Risk comes from the
tool's annotations (read-only -> L0, destructive -> L3) or the server default,
and can be overridden per tool in the panel.

Security: a stdio server is a program started on the server with the server's user
rights. Run third-party servers inside Docker (``docker run -i --rm ...``) — the
command field accepts that directly.
"""

import asyncio
import contextlib
import json
import logging
import re
from contextlib import AsyncExitStack

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from coreassistant.tools.hub import ToolHub
from coreassistant.tools.spec import Risk, ToolContext, ToolResult, ToolSpec

log = logging.getLogger(__name__)
CONNECT_TIMEOUT = 60
CALL_TIMEOUT = 120
_NAME_RE = re.compile(r"[^a-z0-9_]+")


def sanitize(name: str) -> str:
    s = _NAME_RE.sub("_", name.lower()).strip("_") or "tool"
    return s if s[0].isalpha() else f"t_{s}"


def format_result(res) -> ToolResult:
    parts = []
    for c in getattr(res, "content", None) or []:
        kind = getattr(c, "type", "")
        if kind == "text":
            parts.append(c.text)
        elif kind == "image":
            parts.append(f"[изображение {getattr(c, 'mime_type', '')}]")
        elif kind == "resource":
            r = getattr(c, "resource", None)
            parts.append(getattr(r, "text", None) or f"[ресурс {getattr(r, 'uri', '')}]")
        else:
            parts.append(f"[{kind}]")
    if not parts and getattr(res, "structured_content", None) is not None:
        parts.append(json.dumps(res.structured_content, ensure_ascii=False, indent=1))
    return ToolResult("\n".join(parts) or "(пустой ответ)",
                      is_error=bool(getattr(res, "is_error", False)))


class MCPTool:
    def __init__(self, spec: ToolSpec, conn: "MCPConnection", remote_name: str):
        self.spec = spec
        self.conn = conn
        self.remote_name = remote_name

    async def invoke(self, args: dict, ctx: ToolContext) -> ToolResult:
        return await self.conn.call(self.remote_name, args)


class MCPConnection:
    def __init__(self, cfg: dict, env: dict | None, on_change):
        self.cfg = cfg
        self.env = env or {}
        self.on_change = on_change
        self.status = "stopped"  # stopped | connecting | connected | error
        self.error: str | None = None
        self.server_info: str = ""
        self.tools: list = []
        self.session: ClientSession | None = None
        self._stop = asyncio.Event()
        self._ready = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self.status, self.error = "connecting", None
        self._task = asyncio.create_task(self._run(), name=f"mcp-{self.cfg['slug']}")
        try:
            await asyncio.wait_for(self._ready.wait(), CONNECT_TIMEOUT + 5)
        except TimeoutError:
            self.status, self.error = "error", "сервер не ответил при подключении"

    async def _run(self) -> None:
        try:
            async with AsyncExitStack() as stack:
                if self.cfg["transport"] == "stdio":
                    params = StdioServerParameters(command=self.cfg["command"],
                                                   args=list(self.cfg.get("args") or []),
                                                   env=self.env or None)
                    read, write = await stack.enter_async_context(stdio_client(params))
                else:
                    read, write = await stack.enter_async_context(
                        streamable_http_client(self.cfg["url"]))
                session = await stack.enter_async_context(ClientSession(read, write))
                init = await asyncio.wait_for(session.initialize(), CONNECT_TIMEOUT)
                info = getattr(init, "server_info", None)
                self.server_info = f"{getattr(info, 'name', '')} {getattr(info, 'version', '')}"
                tools, cursor = [], None
                while True:
                    page = await session.list_tools(
                        params={"cursor": cursor} if cursor else None)
                    tools.extend(page.tools)
                    cursor = getattr(page, "next_cursor", None)
                    if not cursor:
                        break
                self.session, self.tools, self.status = session, tools, "connected"
                self._ready.set()
                self.on_change(self)
                await self._stop.wait()
        except Exception as e:  # noqa: BLE001 — any failure becomes a visible status
            self.status = "error"
            self.error = f"{type(e).__name__}: {e}"[:500]
            log.warning("MCP %s failed: %s", self.cfg["slug"], self.error)
        finally:
            self.session = None
            if self.status == "connected":
                self.status = "stopped"
            self._ready.set()
            self.on_change(self)

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, 10)
            except (TimeoutError, Exception):
                self._task.cancel()
                with contextlib.suppress(BaseException):
                    await self._task
        self.status = "stopped"

    async def call(self, name: str, args: dict) -> ToolResult:
        if self.session is None:
            return ToolResult(f"MCP-сервер «{self.cfg['name']}» не подключён"
                              + (f": {self.error}" if self.error else ""), is_error=True)
        try:
            res = await asyncio.wait_for(self.session.call_tool(name, args), CALL_TIMEOUT)
        except TimeoutError:
            return ToolResult(f"MCP-инструмент {name} не ответил за {CALL_TIMEOUT} с",
                              is_error=True)
        return format_result(res)


class MCPManager:
    def __init__(self, hub: ToolHub, secrets):
        self.hub = hub
        self.secrets = secrets
        self.conns: dict[str, MCPConnection] = {}  # slug -> connection

    @staticmethod
    def env_secret_name(server_id) -> str:
        return f"mcp_env:{server_id}"

    def _specs(self, conn: MCPConnection) -> list[tuple[ToolSpec, str]]:
        cfg = conn.cfg
        overrides = cfg.get("tool_overrides") or {}
        out = []
        for t in conn.tools:
            ov = overrides.get(t.name, {})
            if ov.get("enabled") is False:
                continue
            ann = getattr(t, "annotations", None)
            if "risk" in ov:
                risk = int(ov["risk"])
            elif ann is not None and getattr(ann, "read_only_hint", None):
                risk = 0
            elif ann is not None and getattr(ann, "destructive_hint", None):
                risk = 3
            else:
                risk = int(cfg.get("default_risk", 2))
            schema = getattr(t, "input_schema", None) or {"type": "object"}
            try:
                jsonschema.Draft202012Validator.check_schema(schema)
            except jsonschema.SchemaError:
                schema = {"type": "object"}
            tool_id = f"mcp.{cfg['slug']}.{sanitize(t.name)}"
            if len(tool_id.replace(".", "__")) > 64:
                continue  # OpenAI function-name limit
            spec = ToolSpec(id=tool_id, title=getattr(t, "title", None) or t.name,
                            description=(t.description or t.name)[:1000],
                            input_schema=schema, risk=Risk(risk), result_trust="untrusted",
                            timeout_s=CALL_TIMEOUT + 10)
            out.append((spec, t.name))
        return out

    def _sync(self, conn: MCPConnection) -> None:
        prefix = f"mcp.{conn.cfg['slug']}."
        self.hub.unregister_prefix(prefix)
        if conn.status == "connected":
            for spec, remote in self._specs(conn):
                self.hub.register(MCPTool(spec, conn, remote))

    async def connect(self, cfg: dict) -> MCPConnection:
        await self.disconnect(cfg["slug"])
        raw = await self.secrets.get(self.env_secret_name(cfg["id"]))
        env = json.loads(raw) if raw else {}
        conn = MCPConnection(cfg, env, self._sync)
        self.conns[cfg["slug"]] = conn
        await conn.start()
        return conn

    async def disconnect(self, slug: str) -> None:
        conn = self.conns.pop(slug, None)
        if conn:
            await conn.stop()
        self.hub.unregister_prefix(f"mcp.{slug}.")

    def resync(self, slug: str) -> None:
        conn = self.conns.get(slug)
        if conn:
            self._sync(conn)

    async def shutdown(self) -> None:
        for slug in list(self.conns):
            await self.disconnect(slug)

    def status(self, slug: str) -> dict:
        conn = self.conns.get(slug)
        if conn is None:
            return {"status": "stopped", "error": None, "tools": [], "server_info": ""}
        specs = {remote: spec for spec, remote in self._specs(conn)} \
            if conn.status == "connected" else {}
        return {
            "status": conn.status, "error": conn.error, "server_info": conn.server_info,
            "tools": [{"name": t.name, "id": specs[t.name].id if t.name in specs else None,
                       "description": (t.description or "")[:300],
                       "risk": int(specs[t.name].risk) if t.name in specs else None,
                       "enabled": t.name in specs,
                       "read_only": bool(getattr(getattr(t, "annotations", None),
                                                 "read_only_hint", False))}
                      for t in conn.tools],
        }
