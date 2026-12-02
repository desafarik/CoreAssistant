"""Google account: OAuth 2.0 (installed-app flow) and the Calendar API.

* The user creates their own OAuth client of type "Desktop app" in Google Cloud and enters
  its id and secret in the panel. Both are stored encrypted (SecretStore).
* Sign-in: authorization code + PKCE, redirect to this server on the loopback address
  (``http://127.0.0.1:<port>/api/v1/integrations/google/callback``) — Google allows any
  loopback port/path for desktop clients, nothing to register. ``state`` is random and
  single-use, so the unauthenticated callback cannot be abused.
* Only the refresh token is persisted (encrypted); access tokens live in memory.
* Plain REST over httpx: no Google client libraries.
"""

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx

from coreassistant.db.models import AppSetting

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CAL_API = "https://www.googleapis.com/calendar/v3"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"  # drafts + send
SCOPES = ("openid", "email", CALENDAR_SCOPE, GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE)
FEATURES = {"calendar": (CALENDAR_SCOPE,), "mail": (GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE)}
CALLBACK_PATH = "/api/v1/integrations/google/callback"
CLIENT_SECRET = "google_oauth_client"  # {"client_id", "client_secret"}
REFRESH_SECRET = "google_refresh_token"
SETTINGS_KEY = "google"
STATE_TTL_S = 600


class GoogleNotConnected(RuntimeError):
    pass


class GoogleError(RuntimeError):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt_payload(token: str) -> dict:
    """Payload of an id_token received directly from Google's token endpoint over TLS."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


class GoogleAccount:
    name = "google"

    def __init__(self, sessions, secrets_store, *, tz,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.sessions = sessions
        self.secrets = secrets_store
        self.tz = tz  # callable -> IANA name of the user's time zone
        self.transport = transport
        self.client: dict | None = None
        self.refresh_token: str | None = None
        self.info: dict = {}  # {"email", "connected_at", "scopes", "calendar_id"}
        self.last_error: str | None = None
        self._access: tuple[str, float] | None = None
        self._pending: dict[str, tuple[str, str, float]] = {}  # state -> (verifier, redirect, t)
        self._lock = asyncio.Lock()

    # ---------- configuration ----------

    async def load(self) -> None:
        raw = await self.secrets.get(CLIENT_SECRET)
        self.client = json.loads(raw) if raw else None
        self.refresh_token = await self.secrets.get(REFRESH_SECRET)
        async with self.sessions() as s:
            row = await s.get(AppSetting, SETTINGS_KEY)
        self.info = dict(row.value) if row else {}

    async def _save_info(self) -> None:
        async with self.sessions.begin() as s:
            row = await s.get(AppSetting, SETTINGS_KEY)
            if row is None:
                s.add(AppSetting(key=SETTINGS_KEY, value=dict(self.info)))
            else:
                row.value = dict(self.info)

    async def set_client(self, client_id: str | None, client_secret: str | None = None) -> dict:
        if client_id:
            client_id = client_id.strip()
            if not client_id.endswith(".apps.googleusercontent.com"):
                raise ValueError("Client ID выглядит не так: должен оканчиваться на "
                                 ".apps.googleusercontent.com")
            if not (client_secret or "").strip():
                raise ValueError("нужен Client secret")
            self.client = {"client_id": client_id, "client_secret": client_secret.strip()}
            await self.secrets.set(CLIENT_SECRET, json.dumps(self.client))
        else:
            await self.disconnect()
            await self.secrets.delete(CLIENT_SECRET)
            self.client = None
        return self.status()

    @property
    def connected(self) -> bool:
        return bool(self.client and self.refresh_token)

    def status(self) -> dict:
        return {"configured": bool(self.client), "connected": self.connected,
                "client_id": (self.client or {}).get("client_id"),
                "email": self.info.get("email"), "connected_at": self.info.get("connected_at"),
                "scopes": self.info.get("scopes", []), "last_error": self.last_error,
                "features": {k: self.has(k) for k in FEATURES},
                "redirect_path": CALLBACK_PATH}

    def has(self, feature: str) -> bool:
        """Was access to this part (calendar / mail) granted at sign-in?"""
        granted = self.info.get("scopes") or []
        return self.connected and all(sc in granted for sc in FEATURES[feature])

    def require(self, feature: str) -> None:
        if not self.connected:
            raise GoogleNotConnected("Google не подключён (панель → Система → Google)")
        if not self.has(feature):
            what = {"calendar": "календарю", "mail": "почте"}[feature]
            raise GoogleNotConnected(f"при входе в Google не был дан доступ к {what} — нажмите "
                                     "«Войти заново» в панели (Система → Google) и отметьте "
                                     "все галочки")

    # ---------- OAuth ----------

    def auth_url(self, redirect_uri: str) -> str:
        if not self.client:
            raise GoogleNotConnected("сначала введите Client ID и Client secret")
        now = time.monotonic()
        self._pending = {k: v for k, v in self._pending.items() if now - v[2] < STATE_TTL_S}
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        self._pending[state] = (verifier, redirect_uri, now)
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        return AUTH_URL + "?" + urlencode({
            "client_id": self.client["client_id"], "redirect_uri": redirect_uri,
            "response_type": "code", "scope": " ".join(SCOPES), "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"})

    async def _token_request(self, data: dict) -> dict:
        async with httpx.AsyncClient(timeout=30, transport=self.transport) as c:
            r = await c.post(TOKEN_URL, data={**data, "client_id": self.client["client_id"],
                                              "client_secret": self.client["client_secret"]})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200:
            err = body.get("error", r.status_code)
            raise GoogleError(f"{err}: {body.get('error_description', '')}".strip(": "))
        return body

    async def finish(self, state: str, code: str | None, error: str | None) -> str:
        """OAuth callback. Returns the connected e-mail; raises ValueError on a bad state."""
        pending = self._pending.pop(state or "", None)
        if not pending or time.monotonic() - pending[2] > STATE_TTL_S:
            raise ValueError("ссылка входа устарела или уже использована — начните заново")
        if error or not code:
            self.last_error = f"Google: {error or 'нет кода'}"
            raise GoogleError(self.last_error)
        verifier, redirect_uri, _ = pending
        tok = await self._token_request({"grant_type": "authorization_code", "code": code,
                                         "redirect_uri": redirect_uri, "code_verifier": verifier})
        if not tok.get("refresh_token"):
            raise GoogleError("Google не выдал refresh token — отзовите доступ приложения в "
                              "myaccount.google.com/permissions и подключите заново")
        granted = tok.get("scope", "").split()
        if not any(all(sc in granted for sc in need) for need in FEATURES.values()):
            raise GoogleError("не дан доступ ни к календарю, ни к почте — при входе отметьте "
                              "галочки")
        self.refresh_token = tok["refresh_token"]
        await self.secrets.set(REFRESH_SECRET, self.refresh_token)
        self._access = (tok["access_token"], time.monotonic() + int(tok.get("expires_in", 3600)))
        email = _jwt_payload(tok.get("id_token", "")).get("email")
        self.info = {"email": email, "connected_at": datetime.now(UTC).isoformat(),
                     "scopes": granted, "calendar_id": "primary"}
        await self._save_info()
        self.last_error = None
        return email or ""

    async def disconnect(self) -> None:
        token = self.refresh_token
        self.refresh_token, self._access, self.info = None, None, {}
        await self.secrets.delete(REFRESH_SECRET)
        await self._save_info()
        if token:  # best effort: also revoke on Google's side
            try:
                async with httpx.AsyncClient(timeout=15, transport=self.transport) as c:
                    await c.post(REVOKE_URL, data={"token": token})
            except httpx.HTTPError:
                pass

    async def access_token(self) -> str:
        if not self.connected:
            raise GoogleNotConnected("Google не подключён (панель → Система → Google)")
        async with self._lock:
            if self._access and time.monotonic() < self._access[1] - 60:
                return self._access[0]
            try:
                tok = await self._token_request({"grant_type": "refresh_token",
                                                 "refresh_token": self.refresh_token})
            except GoogleError as e:
                if "invalid_grant" in str(e):
                    # revoked, password changed, or a 7-day token of an app in "Testing"
                    self.last_error = ("доступ отозван или истёк — подключите Google заново "
                                       "(см. «Публикация приложения» в инструкции)")
                    self.refresh_token = None
                    await self.secrets.delete(REFRESH_SECRET)
                    raise GoogleNotConnected(self.last_error) from e
                raise
            self._access = (tok["access_token"],
                            time.monotonic() + int(tok.get("expires_in", 3600)))
            self.last_error = None
            return self._access[0]

    async def api(self, method: str, url: str, **kw) -> dict:
        token = await self.access_token()
        async with httpx.AsyncClient(timeout=30, transport=self.transport) as c:
            r = await c.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
        if r.status_code == 401:  # access token revoked early: drop it, retry once
            self._access = None
            token = await self.access_token()
            async with httpx.AsyncClient(timeout=30, transport=self.transport) as c:
                r = await c.request(method, url, headers={"Authorization": f"Bearer {token}"},
                                    **kw)
        if r.status_code == 204:
            return {}
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400:
            msg = (body.get("error") or {}).get("message") if isinstance(body.get("error"),
                                                                        dict) else None
            raise GoogleError(f"Google Calendar {r.status_code}: {msg or r.text[:200]}")
        return body


# ---------------------------------------------------------------- Calendar

class Calendar:
    """Events of one calendar (the primary one by default), in the user's time zone."""

    def __init__(self, account: GoogleAccount):
        self.account = account

    @property
    def cal(self) -> str:
        return self.account.info.get("calendar_id") or "primary"

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.account.tz())

    def _url(self, suffix: str = "") -> str:
        return f"{CAL_API}/calendars/{quote(self.cal, safe='')}/events{suffix}"

    async def events(self, start: datetime, end: datetime, query: str | None = None,
                     limit: int = 50) -> list[dict]:
        self.account.require("calendar")
        params = {"timeMin": start.isoformat(), "timeMax": end.isoformat(),
                  "singleEvents": "true", "orderBy": "startTime", "maxResults": min(limit, 250),
                  "timeZone": self.account.tz()}
        if query:
            params["q"] = query
        body = await self.account.api("GET", self._url(), params=params)
        return [e for e in body.get("items", []) if e.get("status") != "cancelled"]

    def _times(self, start: datetime | date, end: datetime | date | None,
               all_day: bool) -> dict:
        tz = self.account.tz()
        if all_day:
            d0 = start.date() if isinstance(start, datetime) else start
            # "с 20 по 22" — the user's last day is inclusive; Google's end date is exclusive
            last = (end.date() if isinstance(end, datetime) else end) if end else d0
            d1 = max(last, d0) + timedelta(days=1)
            return {"start": {"date": d0.isoformat()}, "end": {"date": d1.isoformat()}}
        end = end or start + timedelta(hours=1)
        if end <= start:
            raise ValueError("конец события раньше начала")
        return {"start": {"dateTime": start.isoformat(), "timeZone": tz},
                "end": {"dateTime": end.isoformat(), "timeZone": tz}}

    async def create(self, title: str, start, end=None, *, all_day: bool = False,
                     location: str = "", description: str = "",
                     reminder_min: int | None = None) -> dict:
        self.account.require("calendar")
        body = {"summary": title, **self._times(start, end, all_day)}
        if location:
            body["location"] = location
        if description:
            body["description"] = description
        if reminder_min is not None:
            body["reminders"] = {"useDefault": False,
                                 "overrides": [{"method": "popup", "minutes": reminder_min}]}
        # no attendees: invitations are e-mails to other people (not supported here)
        return await self.account.api("POST", self._url(), json=body,
                                      params={"sendUpdates": "none"})

    async def get(self, event_id: str) -> dict:
        return await self.account.api("GET", self._url(f"/{quote(event_id, safe='')}"))

    async def update(self, event_id: str, **fields) -> dict:
        patch: dict = {}
        if fields.get("title"):
            patch["summary"] = fields["title"]
        for k in ("location", "description"):
            if k in fields and fields[k] is not None:
                patch[k] = fields[k]
        if fields.get("start") is not None:
            patch.update(self._times(fields["start"], fields.get("end"),
                                     bool(fields.get("all_day"))))
        elif fields.get("end") is not None:
            raise ValueError("чтобы изменить время, передайте и начало (start)")
        if fields.get("reminder_min") is not None:
            patch["reminders"] = {"useDefault": False, "overrides": [
                {"method": "popup", "minutes": int(fields["reminder_min"])}]}
        if not patch:
            raise ValueError("нечего менять")
        return await self.account.api("PATCH", self._url(f"/{quote(event_id, safe='')}"),
                                      json=patch, params={"sendUpdates": "none"})

    async def delete(self, event_id: str) -> None:
        await self.account.api("DELETE", self._url(f"/{quote(event_id, safe='')}"),
                               params={"sendUpdates": "none"})

    # ---------- formatting ----------

    def when(self, e: dict) -> str:
        z = self.zone()
        s, en = e.get("start", {}), e.get("end", {})
        if "date" in s:
            d0 = date.fromisoformat(s["date"])
            d1 = date.fromisoformat(en.get("date", s["date"])) - timedelta(days=1)
            return f"{d0:%d.%m.%Y}" + (f"–{d1:%d.%m.%Y}" if d1 > d0 else "") + " (весь день)"
        t0 = datetime.fromisoformat(s["dateTime"]).astimezone(z)
        t1 = datetime.fromisoformat(en["dateTime"]).astimezone(z) if en.get("dateTime") else t0
        tail = f"{t1:%H:%M}" if t1.date() == t0.date() else f"{t1:%d.%m.%Y %H:%M}"
        return f"{t0:%d.%m.%Y %H:%M}–{tail}"

    def line(self, e: dict) -> str:
        parts = [e.get("id", ""), self.when(e), e.get("summary") or "(без названия)"]
        if e.get("location"):
            parts.append(f"место: {e['location']}")
        org = (e.get("organizer") or {})
        if org and not org.get("self"):
            parts.append(f"от: {org.get('email', '?')}")
        return " | ".join(parts)

    async def today_lines(self) -> list[str]:
        """For the morning digest: '• 10:00–11:00 Врач'."""
        z = self.zone()
        start = datetime.now(z).replace(hour=0, minute=0, second=0, microsecond=0)
        out = []
        for e in await self.events(start, start + timedelta(days=1), limit=30):
            s = e.get("start", {})
            t = ("весь день" if "date" in s else
                 f"{datetime.fromisoformat(s['dateTime']).astimezone(z):%H:%M}")
            out.append(f"• {t} — {e.get('summary') or '(без названия)'}")
        return out
