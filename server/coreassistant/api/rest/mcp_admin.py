"""Admin API: MCP servers (external tool providers) and the audit log."""

import json
import re
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.api.state import mcp_cfg
from coreassistant.db.models import MCPServer, utcnow

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
_SLUG = re.compile(r"^[a-z][a-z0-9_]{1,30}$")


class MCPIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str
    transport: Literal["stdio", "http"]
    command: str = ""
    args: list[str] = []
    url: str = ""
    default_risk: int = Field(2, ge=0, le=4)
    env: dict[str, str] = {}
    grant_secretary: bool = True  # read-only tools automatically, the rest via approval
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self):
        if not _SLUG.match(self.slug):
            raise ValueError("slug: латиница в нижнем регистре, цифры, _ (2–31 символ)")
        if self.transport == "stdio" and not self.command.strip():
            raise ValueError("для stdio нужна команда")
        if self.transport == "http" and not re.match(r"^https?://", self.url):
            raise ValueError("для http нужен адрес http(s)://")
        return self


class MCPPatch(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    default_risk: int | None = Field(None, ge=0, le=4)
    tool_overrides: dict[str, dict] | None = None
    command: str | None = None
    args: list[str] | None = None
    url: str | None = None
    env: dict[str, str] | None = None  # replaces stored env; {} clears


async def _out(state, row: MCPServer) -> dict:
    env_raw = await state.secrets.get(state.mcp.env_secret_name(row.id))
    return {"id": str(row.id), "slug": row.slug, "name": row.name, "transport": row.transport,
            "command": row.command, "args": row.args, "url": row.url, "enabled": row.enabled,
            "default_risk": row.default_risk, "tool_overrides": row.tool_overrides,
            "env_keys": sorted(json.loads(env_raw)) if env_raw else [],
            **state.mcp.status(row.slug)}


@router.get("/mcp")
async def list_mcp(state: State, _: AdminDevice):
    async with state.sessions() as s:
        rows = (await s.execute(select(MCPServer).order_by(MCPServer.created_at))).scalars().all()
    return [await _out(state, r) for r in rows]


@router.post("/mcp", status_code=201)
async def add_mcp(body: MCPIn, state: State, admin: AdminDevice):
    async with state.sessions.begin() as s:
        if await s.scalar(select(MCPServer).where(MCPServer.slug == body.slug)):
            raise HTTPException(409, f"сервер с кодом «{body.slug}» уже есть")
        row = MCPServer(slug=body.slug, name=body.name, transport=body.transport,
                        command=body.command.strip(), args=body.args, url=body.url.strip(),
                        default_risk=body.default_risk, enabled=body.enabled, tool_overrides={})
        s.add(row)
    if body.env:
        await state.secrets.set(state.mcp.env_secret_name(row.id), json.dumps(body.env))
    if body.grant_secretary:
        grants = state.config.current.model_dump()["grants"]
        pattern = f"mcp.{body.slug}.*"
        lst = grants.setdefault("secretary", [])
        if not any(g["pattern"] == pattern for g in lst):
            lst.append({"pattern": pattern, "max_auto_risk": 0, "paths": [], "domains": []})
            await state.config.update({"grants": grants}, admin.id)
            await state.config.apply(state)
    await state.audit.write(actor(admin), "mcp", target=body.slug, status="added",
                            details={"transport": body.transport, "command": body.command,
                                     "args": body.args, "url": body.url,
                                     "env_keys": sorted(body.env), "grant": body.grant_secretary})
    if row.enabled:
        await state.mcp.connect(mcp_cfg(row))
    return await _out(state, row)


@router.patch("/mcp/{server_id}")
async def update_mcp(server_id: uuid.UUID, body: MCPPatch, state: State, admin: AdminDevice):
    async with state.sessions.begin() as s:
        row = await s.get(MCPServer, server_id)
        if row is None:
            raise HTTPException(404, "server not found")
        changes = body.model_dump(exclude_none=True, exclude={"env"})
        for k, v in changes.items():
            setattr(row, k, v)
        row.updated_at = utcnow()
    if body.env is not None:
        name = state.mcp.env_secret_name(row.id)
        if body.env:
            await state.secrets.set(name, json.dumps(body.env))
        else:
            await state.secrets.delete(name)
    await state.audit.write(actor(admin), "mcp", target=row.slug, status="updated",
                            details={"fields": sorted(changes) + (["env"] if body.env is not None
                                                                  else [])})
    reconnect = {"enabled", "command", "args", "url"} & set(changes) or body.env is not None
    if not row.enabled:
        await state.mcp.disconnect(row.slug)
    elif reconnect or row.slug not in state.mcp.conns:
        await state.mcp.connect(mcp_cfg(row))
    else:  # risk / overrides only: re-register tools without reconnecting
        state.mcp.conns[row.slug].cfg = mcp_cfg(row)
        state.mcp.resync(row.slug)
    return await _out(state, row)


@router.post("/mcp/{server_id}/reconnect")
async def reconnect_mcp(server_id: uuid.UUID, state: State, _: AdminDevice):
    async with state.sessions() as s:
        row = await s.get(MCPServer, server_id)
    if row is None:
        raise HTTPException(404, "server not found")
    await state.mcp.connect(mcp_cfg(row))
    return await _out(state, row)


@router.delete("/mcp/{server_id}", status_code=204)
async def delete_mcp(server_id: uuid.UUID, state: State, admin: AdminDevice):
    async with state.sessions.begin() as s:
        row = await s.get(MCPServer, server_id)
        if row is None:
            raise HTTPException(404, "server not found")
        slug = row.slug
        await s.delete(row)
    await state.mcp.disconnect(slug)
    await state.secrets.delete(state.mcp.env_secret_name(server_id))
    grants = state.config.current.model_dump()["grants"]
    for p, lst in grants.items():
        grants[p] = [g for g in lst if not g["pattern"].startswith(f"mcp.{slug}.")]
    await state.config.update({"grants": grants}, admin.id)
    await state.config.apply(state)
    await state.audit.write(actor(admin), "mcp", target=slug, status="deleted")


# ---------- audit ----------

@router.get("/audit")
async def audit_list(state: State, _: AdminDevice, kind: str | None = None,
                     limit: int = Query(100, ge=1, le=500), before_id: int | None = None):
    return await state.audit.list(kind=kind, limit=limit, before_id=before_id)


@router.get("/audit/verify")
async def audit_verify(state: State, _: AdminDevice):
    return await state.audit.verify()
