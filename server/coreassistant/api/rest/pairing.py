"""Pairing a phone: the admin panel shows a 6-digit code, the app exchanges it for a token.

``POST /api/v1/admin/pairing`` (admin) → ``{"code", "expires_in", "urls"}`` — one active code,
valid 10 minutes. ``POST /api/v1/pair`` ``{"code", "name"}`` (no token) → a new device token
(role "user"). A code survives at most 5 wrong guesses, then it is burnt; the code is the only
secret, so it is compared in constant time and never logged.
"""

import hmac
import ipaddress
import secrets
import socket
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.auth.tokens import create_device

router = APIRouter(prefix="/api/v1", tags=["pairing"])

CODE_TTL_S = 600
MAX_TRIES = 5
_pending: dict = {}  # {"code", "expires", "tries", "name"}


class PairingIn(BaseModel):
    name: str = Field(default="Телефон", min_length=1, max_length=200)


class PairIn(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    name: str | None = Field(default=None, max_length=200)


def lan_addresses() -> list[str]:
    """Private IPv4 addresses of this machine (what to type on the phone)."""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:  # the default-route interface
        try:
            s.connect(("192.0.2.1", 9))  # TEST-NET: nothing is sent for UDP connect
            found.add(s.getsockname()[0])
        except OSError:
            pass
    out = []
    for a in found:
        ip = ipaddress.ip_address(a)
        if ip.is_private and not ip.is_loopback and not ip.is_link_local:
            out.append(a)
    return sorted(out, key=lambda a: (not a.startswith("192.168."), a))


@router.post("/admin/pairing")
async def start_pairing(body: PairingIn, request: Request, state: State, admin: AdminDevice):
    code = f"{secrets.randbelow(10**6):06d}"
    _pending.clear()
    _pending.update(code=code, expires=time.monotonic() + CODE_TTL_S, tries=0,
                    name=body.name.strip())
    await state.audit.write(actor(admin), "pairing", status="started")
    port = request.url.port or 8100
    return {"code": code, "expires_in": CODE_TTL_S,
            "urls": [f"http://{a}:{port}" for a in lan_addresses()]}


@router.post("/pair")
async def pair(body: PairIn, state: State):
    if not _pending or time.monotonic() > _pending["expires"]:
        _pending.clear()
        raise HTTPException(410, "код устарел — получите новый в панели («Устройства»)")
    if not hmac.compare_digest(body.code, _pending["code"]):
        _pending["tries"] += 1
        left = MAX_TRIES - _pending["tries"]
        if left <= 0:
            _pending.clear()
            await state.audit.write("pairing", "pairing", status="burnt")
            raise HTTPException(410, "слишком много попыток — получите новый код в панели")
        raise HTTPException(403, f"неверный код (осталось попыток: {left})")
    name = (body.name or _pending["name"]).strip() or "Телефон"
    _pending.clear()
    device, token = await create_device(state.sessions, name, "user")
    await state.audit.write("pairing", "device", target=f"{device.name}#{str(device.id)[:8]}",
                            status="created", details={"role": device.role, "via": "pairing"})
    return {"token": token, "device_id": str(device.id), "name": device.name}
