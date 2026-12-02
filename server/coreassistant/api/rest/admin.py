"""Admin API: settings, LLM key and models, tools and grants, devices, runs, stats, system.

Every endpoint requires a device with role 'admin'.
"""

import asyncio
import os
import platform
import sys
import time
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, text

from coreassistant import __version__
from coreassistant.admin.config import OPENROUTER_KEY
from coreassistant.admin.stats import dashboard
from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.auth.tokens import ROLES, create_device
from coreassistant.db.models import Chat, Device, LLMCall, Message, Run, RunEvent
from coreassistant.documents import ocr
from coreassistant.llm.types import CallContext, LLMError, ProviderError
from coreassistant.tools.builtin.python_sandbox import sandbox_status

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


# ---------- settings ----------

@router.get("/config")
async def get_config(state: State, _: AdminDevice):
    cfg = state.config
    return {"config": cfg.current.model_dump(), "defaults": cfg.defaults.model_dump(),
            "updated_at": cfg.updated_at.isoformat() if cfg.updated_at else None}


@router.put("/config")
async def update_config(patch: dict, state: State, admin: AdminDevice):
    unknown = set(patch) - set(state.config.current.model_fields)
    if unknown:
        raise HTTPException(422, f"неизвестные поля: {', '.join(sorted(unknown))}")
    try:
        await state.config.update(patch, admin.id)
    except ValidationError as e:
        raise HTTPException(422, _errors(e)) from None
    await state.config.apply(state)
    await state.audit.write(actor(admin), "config", target=",".join(sorted(patch)),
                            status="updated", details={"fields": sorted(patch)})
    return await get_config(state, admin)


@router.post("/config/reset")
async def reset_config(state: State, admin: AdminDevice):
    await state.config.reset()
    await state.config.apply(state)
    await state.audit.write(actor(admin), "config", target="*", status="reset")
    return await get_config(state, admin)


class KillSwitch(BaseModel):
    engaged: bool


@router.post("/kill-switch")
async def kill_switch(body: KillSwitch, state: State, admin: AdminDevice):
    active = len(state.manager.tasks)
    await state.config.update({"kill_switch": body.engaged}, admin.id)
    await state.config.apply(state)
    await state.audit.write(actor(admin), "kill_switch",
                            status="engaged" if body.engaged else "released",
                            details={"cancelled_runs": active if body.engaged else 0})
    return {"engaged": body.engaged, "cancelled_runs": active if body.engaged else 0}


def _errors(e: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, err['loc'])) or 'config'}: "
        f"{err['msg'].removeprefix('Value error, ')}"
        for err in e.errors())


# ---------- LLM ----------

class ApiKeyIn(BaseModel):
    api_key: str = Field(min_length=10, max_length=500)


async def _key_status(state) -> dict:
    _, source = await state.config.api_key()
    info = await state.secrets.info(OPENROUTER_KEY)
    return {"source": source, "panel": info,
            "env_set": state.settings.openrouter_api_key is not None,
            "master_key_file": str(state.secrets.key_file)}


@router.get("/llm/key")
async def get_key(state: State, _: AdminDevice):
    return await _key_status(state)


@router.put("/llm/key")
async def set_key(body: ApiKeyIn, state: State, admin: AdminDevice):
    await state.secrets.set(OPENROUTER_KEY, body.api_key.strip())
    await state.config.apply(state)
    await state.audit.write(actor(admin), "secret", target=OPENROUTER_KEY, status="set",
                            details={"hint": body.api_key.strip()[-4:]})
    return await _key_status(state)


@router.delete("/llm/key")
async def delete_key(state: State, admin: AdminDevice):
    await state.secrets.delete(OPENROUTER_KEY)
    await state.config.apply(state)
    await state.audit.write(actor(admin), "secret", target=OPENROUTER_KEY, status="deleted")
    return await _key_status(state)


@router.post("/llm/key/check")
async def check_key(state: State, _: AdminDevice):
    provider = state.gateway.providers["openrouter"]
    try:
        data = await provider.key_info()
    except ProviderError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # network
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "label": data.get("label"), "limit": data.get("limit"),
            "usage": data.get("usage"), "limit_remaining": data.get("limit_remaining"),
            "is_free_tier": data.get("is_free_tier")}


_catalog: dict = {"ts": 0.0, "items": []}


@router.get("/llm/catalog")
async def catalog(state: State, _: AdminDevice, refresh: bool = False):
    if refresh or time.time() - _catalog["ts"] > 3600 or not _catalog["items"]:
        try:
            raw = await state.gateway.providers["openrouter"].list_models()
        except Exception as e:
            if _catalog["items"]:
                return {"items": _catalog["items"], "stale": True, "error": str(e)}
            raise HTTPException(502, f"Каталог моделей недоступен: {e}") from None
        items = []
        for m in raw:
            pricing = m.get("pricing") or {}

            def per_m(v):
                try:
                    return round(float(v) * 1e6, 4)
                except (TypeError, ValueError):
                    return None

            items.append({
                "id": m.get("id"), "name": m.get("name"),
                "context": m.get("context_length"),
                "price_in": per_m(pricing.get("prompt")),
                "price_out": per_m(pricing.get("completion")),
                "tools": "tools" in (m.get("supported_parameters") or []),
                "structured": "structured_outputs" in (m.get("supported_parameters") or []),
                "created": m.get("created"),
            })
        items.sort(key=lambda x: -(x["created"] or 0))
        _catalog.update(ts=time.time(), items=items)
    return {"items": _catalog["items"], "stale": False}


class RoleTest(BaseModel):
    role: str = "chat"
    prompt: str = Field("Ответь одним коротким предложением: ты на связи?", max_length=2000)


@router.post("/llm/test")
async def test_role(body: RoleTest, state: State, _: AdminDevice):
    started = time.monotonic()
    try:
        res = await state.gateway.complete(
            body.role, [{"role": "user", "content": body.prompt}],
            ctx=CallContext(principal="admin:test"))
    except LLMError as e:
        return {"ok": False, "error": str(e), "ms": int((time.monotonic() - started) * 1000)}
    return {"ok": True, "model": res.model, "content": res.content,
            "ms": int((time.monotonic() - started) * 1000),
            "cost_usd": res.usage.cost_usd, "prompt_tokens": res.usage.prompt_tokens,
            "completion_tokens": res.usage.completion_tokens}


# ---------- tools ----------

@router.get("/tools")
async def tools(state: State, _: AdminDevice):
    policy = state.manager.runtime.policy
    principals = sorted(policy.grants)
    out = []
    for spec in state.hub.specs():
        access = {}
        for p in principals:
            if spec.id in policy.disabled:
                access[p] = "disabled"
                continue
            grant = policy._grant(p, spec.id)
            if grant is None:
                access[p] = "none"
            elif spec.risk > grant.max_auto_risk:
                access[p] = "approval"
            else:
                access[p] = "auto"
        out.append({"id": spec.id, "title": spec.title, "description": spec.description,
                    "risk": int(spec.risk), "trust": spec.result_trust,
                    "timeout_s": spec.timeout_s, "enabled": spec.id not in policy.disabled,
                    "access": access})
    return {"tools": out, "principals": principals}


# ---------- devices ----------

class DeviceOut(BaseModel):
    id: uuid.UUID
    name: str
    role: str
    created_at: datetime
    last_seen_at: datetime | None
    revoked_at: datetime | None


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role: str = "user"


@router.get("/devices", response_model=list[DeviceOut])
async def devices(state: State, _: AdminDevice):
    async with state.sessions() as s:
        rows = (await s.execute(select(Device).order_by(Device.created_at))).scalars().all()
    return [DeviceOut.model_validate(d, from_attributes=True) for d in rows]


@router.post("/devices", status_code=201)
async def add_device(body: DeviceIn, state: State, admin: AdminDevice):
    if body.role not in ROLES:
        raise HTTPException(422, f"роль должна быть одной из: {', '.join(ROLES)}")
    device, token = await create_device(state.sessions, body.name.strip(), body.role)
    await state.audit.write(actor(admin), "device", target=f"{device.name}#{str(device.id)[:8]}",
                            status="created", details={"role": device.role})
    return {"device": DeviceOut.model_validate(device, from_attributes=True), "token": token}


@router.post("/devices/{device_id}/revoke")
async def revoke_device(device_id: uuid.UUID, state: State, admin: AdminDevice):
    async with state.sessions.begin() as s:
        device = await s.get(Device, device_id)
        if device is None:
            raise HTTPException(404, "device not found")
        if device.revoked_at is None and device.role == "admin":
            admins = await s.scalar(select(func.count(Device.id)).where(
                Device.role == "admin", Device.revoked_at.is_(None)))
            if admins <= 1:
                raise HTTPException(409, "нельзя отозвать последнего администратора")
        device.revoked_at = device.revoked_at or datetime.now(UTC)
    await state.audit.write(actor(admin), "device", target=f"{device.name}#{str(device.id)[:8]}",
                            status="revoked")
    return {"revoked": True, "self": device_id == admin.id}


# ---------- runs ----------

@router.get("/runs")
async def runs(state: State, _: AdminDevice, status: str | None = None,
               limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    async with state.sessions() as s:
        q = select(Run, Chat.title).join(Chat, Chat.id == Run.chat_id, isouter=True)
        if status:
            q = q.where(Run.status == status)
        rows = (await s.execute(q.order_by(Run.created_at.desc()).offset(offset)
                                .limit(limit))).all()
    active = set(state.manager.tasks)
    return [{
        "id": str(r.id), "chat_id": str(r.chat_id) if r.chat_id else None,
        "chat_title": title, "principal": r.principal, "status": r.status,
        "tainted": r.tainted, "error": r.error, "usage": r.usage,
        "created_at": r.created_at.isoformat(),
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "duration_ms": int((r.finished_at - r.created_at).total_seconds() * 1000)
        if r.finished_at else None,
        "active": r.id in active,
    } for r, title in rows]


# ---------- stats & system ----------

@router.get("/stats")
async def stats(state: State, _: AdminDevice, days: int = Query(7, ge=1, le=366)):
    return await dashboard(state.sessions, state.config.current.timezone, days)


def _dir_stats(path, cap: int = 20000) -> dict:
    files = size = 0
    truncated = False
    for root, _dirs, names in os.walk(path):
        for n in names:
            files += 1
            try:
                size += os.path.getsize(os.path.join(root, n))
            except OSError:
                pass
            if files >= cap:
                truncated = True
                break
        if truncated:
            break
    return {"files": files, "bytes": size, "truncated": truncated}


@router.get("/system")
async def system(state: State, _: AdminDevice):
    db_ok, db_error, counts = True, None, {}
    started = time.monotonic()
    try:
        async with state.sessions() as s:
            await s.execute(text("SELECT 1"))
            for name, model in (("chats", Chat), ("messages", Message), ("runs", Run),
                                ("llm_calls", LLMCall), ("run_events", RunEvent),
                                ("devices", Device)):
                counts[name] = await s.scalar(select(func.count()).select_from(model))
    except Exception as e:
        db_ok, db_error = False, f"{type(e).__name__}: {e}"
    db_ms = int((time.monotonic() - started) * 1000)

    active = []
    if state.manager.tasks:
        async with state.sessions() as s:
            rows = (await s.execute(select(Run, Chat.title)
                                    .join(Chat, Chat.id == Run.chat_id, isouter=True)
                                    .where(Run.id.in_(list(state.manager.tasks))))).all()
        active = [{"id": str(r.id), "chat_title": t, "status": r.status,
                   "created_at": r.created_at.isoformat()} for r, t in rows]

    workspace = state.manager.runtime.workspace
    key, source = await state.config.api_key()
    url = state.settings.database_url
    return {
        "version": __version__,
        "python": sys.version.split()[0], "platform": platform.platform(),
        "started_at": state.started_at.isoformat(),
        "uptime_s": int((datetime.now(UTC) - state.started_at).total_seconds()),
        "db": {"ok": db_ok, "error": db_error, "dialect": state.engine.dialect.name,
               "ping_ms": db_ms, "counts": counts,
               "url": url.split("@")[-1] if "@" in url else url},
        "workspace": {"path": str(workspace), **_dir_stats(workspace)},
        "llm_key": {"source": source, "set": bool(key)},
        "kill_switch": state.config.current.kill_switch,
        "active_runs": active,
        "sandbox": await sandbox_status(state.settings.sandbox_image),
        "ocr": (await asyncio.to_thread(ocr.engine().status)) if state.settings.ocr_enabled
        else {"available": False, "error": "выключено настройкой CA_OCR_ENABLED"},
        "mcp": {slug: c.status for slug, c in state.mcp.conns.items()},
        "approvals_pending": len(await state.approvals.list("pending")),
        "master_key_file": str(state.secrets.key_file),
    }
