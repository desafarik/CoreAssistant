"""Device tokens.

Stage 1: an opaque random token per device, stored only as SHA-256. Created by the
CLI on the server (``python -m coreassistant.cli create-device``). QR pairing and
short-lived access tokens arrive with the Android client (docs/ARCHITECTURE.md D.12).
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Device

_TOUCH_EVERY = timedelta(minutes=5)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


ROLES = ("admin", "user")


async def create_device(sessions: async_sessionmaker, name: str,
                        role: str = "admin") -> tuple[Device, str]:
    if role not in ROLES:
        raise ValueError(f"unknown role: {role}")
    token = "ca_" + secrets.token_urlsafe(32)
    async with sessions.begin() as s:
        device = Device(name=name, role=role, token_hash=hash_token(token))
        s.add(device)
    return device, token


async def authenticate(sessions: async_sessionmaker, token: str | None) -> Device | None:
    if not token:
        return None
    async with sessions.begin() as s:
        device = await s.scalar(select(Device).where(Device.token_hash == hash_token(token)))
        if device is None or device.revoked_at is not None:
            return None
        now = datetime.now(UTC)
        last = device.last_seen_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if last is None or now - last > _TOUCH_EVERY:
            device.last_seen_at = now
        return device
