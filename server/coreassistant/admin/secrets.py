"""Encrypted secrets (API keys entered in the panel).

Ciphertext lives in the DB, the master key in a file outside it (docs/ARCHITECTURE.md
D.8.3) — a DB dump or backup alone does not reveal the keys. Default key file:
``<data_dir>/secrets/master.key`` (created on first use) or ``CA_MASTER_KEY_FILE``.
"""

import os
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import async_sessionmaker

from coreassistant.db.models import Secret, utcnow


def load_or_create_key(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


class SecretStore:
    def __init__(self, sessions: async_sessionmaker, key_file: Path):
        self.sessions = sessions
        self.key_file = key_file
        self._fernet = Fernet(load_or_create_key(key_file))

    async def get(self, name: str) -> str | None:
        async with self.sessions() as s:
            row = await s.get(Secret, name)
        if row is None:
            return None
        try:
            return self._fernet.decrypt(row.ciphertext.encode()).decode()
        except InvalidToken:
            return None  # master key was replaced: the secret must be entered again

    async def set(self, name: str, value: str) -> None:
        token = self._fernet.encrypt(value.encode()).decode()
        hint = value[-4:] if len(value) >= 8 else ""
        async with self.sessions.begin() as s:
            row = await s.get(Secret, name)
            if row is None:
                s.add(Secret(name=name, ciphertext=token, hint=hint))
            else:
                row.ciphertext, row.hint, row.updated_at = token, hint, utcnow()

    async def delete(self, name: str) -> bool:
        async with self.sessions.begin() as s:
            row = await s.get(Secret, name)
            if row is None:
                return False
            await s.delete(row)
            return True

    async def info(self, name: str) -> dict:
        async with self.sessions() as s:
            row = await s.get(Secret, name)
        if row is None:
            return {"set": False}
        readable = await self.get(name) is not None
        updated: datetime = row.updated_at
        return {"set": True, "hint": row.hint, "readable": readable,
                "updated_at": updated.isoformat()}
