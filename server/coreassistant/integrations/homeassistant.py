"""Home Assistant: the user's smart home over its REST API.

* The user enters the address of their Home Assistant (``http://homeassistant.local:8123``)
  and a long-lived access token (profile → Security). The token is stored encrypted
  (SecretStore); the address and server info go to AppSetting.
* Plain REST over httpx: ``/api/states``, ``/api/services/<domain>/<service>``,
  ``/api/history/period``, ``/api/template`` (areas). No client library.
* What the assistant may do without asking is decided here by code, not by the model:
  ``SAFE_SERVICES`` (lights, switches, climate, media, blinds…) vs everything else (locks,
  alarm, garage doors, scripts…), which goes through a confirmation tool. Server-level
  domains (restart, add-ons, backups, shell commands) are refused outright.
* Free-text states (e.g. a phone-notification sensor) can carry text written by other
  people: listings show only numbers and known enum states; the full text is available
  through a separate tool whose result is marked untrusted.
"""

import asyncio
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import httpx

from coreassistant.db.models import AppSetting

log = logging.getLogger(__name__)

TOKEN_SECRET = "homeassistant_token"
SETTINGS_KEY = "homeassistant"
STATES_TTL_S = 5.0
AREAS_TTL_S = 600.0
TIMEOUT_S = 20.0

# Services the assistant may call on its own (risk L2). Anything else: confirmation.
SAFE_SERVICES: dict[str, set[str]] = {
    "light": {"turn_on", "turn_off", "toggle"},
    "switch": {"turn_on", "turn_off", "toggle"},
    "fan": {"turn_on", "turn_off", "toggle", "set_percentage", "oscillate", "set_direction",
            "set_preset_mode", "increase_speed", "decrease_speed"},
    "media_player": {"turn_on", "turn_off", "toggle", "media_play", "media_pause",
                     "media_play_pause", "media_stop", "media_next_track",
                     "media_previous_track", "volume_set", "volume_up", "volume_down",
                     "volume_mute", "select_source"},
    "climate": {"turn_on", "turn_off", "set_temperature", "set_hvac_mode", "set_fan_mode",
                "set_preset_mode", "set_humidity", "set_swing_mode"},
    "water_heater": {"turn_on", "turn_off", "set_temperature", "set_operation_mode"},
    "humidifier": {"turn_on", "turn_off", "toggle", "set_humidity", "set_mode"},
    "cover": {"open_cover", "close_cover", "stop_cover", "set_cover_position", "toggle",
              "open_cover_tilt", "close_cover_tilt", "set_cover_tilt_position"},
    "vacuum": {"start", "pause", "stop", "return_to_base", "locate"},
    "scene": {"turn_on"},
    "input_boolean": {"turn_on", "turn_off", "toggle"},
    "input_number": {"set_value", "increment", "decrement"},
    "input_select": {"select_option", "select_next", "select_previous"},
}
# Covers that let people into the house are not "blinds": they always need confirmation.
ENTRY_COVER_CLASSES = {"garage", "gate", "door"}
SAFE_DATA_KEYS = {
    "brightness_pct", "brightness_step_pct", "color_temp_kelvin", "rgb_color", "color_name",
    "transition", "flash", "effect", "temperature", "target_temp_low", "target_temp_high",
    "hvac_mode", "fan_mode", "preset_mode", "swing_mode", "humidity", "mode", "percentage",
    "oscillating", "direction", "position", "tilt_position", "volume_level",
    "is_volume_muted", "source", "option", "value", "operation_mode",
}
# Never from the assistant, not even with confirmation: the server itself, add-ons,
# backups, shell access, configuration.
FORBIDDEN_DOMAINS = {
    "homeassistant", "hassio", "backup", "recorder", "system_log", "logger", "shell_command",
    "python_script", "pyscript", "frontend", "lovelace", "cloud", "auth", "person",
    "zone", "update", "ffmpeg", "hacs",
}

# Domains whose state is always one of a known small set (or a zone name for people).
ENUM_DOMAINS = {
    "light", "switch", "fan", "cover", "lock", "climate", "binary_sensor",
    "alarm_control_panel", "vacuum", "media_player", "person", "device_tracker",
    "input_boolean", "sun", "humidifier", "water_heater", "valve", "siren", "scene", "script",
    "automation", "button", "timer", "input_select", "select", "remote", "camera", "weather",
    "lawn_mower", "input_number", "number",
}
TEXT_DOMAINS = {"input_text", "text", "event", "notify", "todo", "conversation", "tts", "stt",
                "image", "update"}
_NUM = re.compile(r"^-?\d+(?:[.,]\d+)?$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][\d:.+\-Z]*)?$")
_ENUM_WORD = re.compile(r"^[a-z_]{1,24}$")
STATE_RU = {"on": "вкл", "off": "выкл", "open": "открыто", "closed": "закрыто",
            "opening": "открывается", "closing": "закрывается", "locked": "заперто",
            "unlocked": "не заперто", "home": "дома", "not_home": "не дома",
            "unavailable": "недоступно", "unknown": "неизвестно", "playing": "играет",
            "paused": "пауза", "idle": "ожидание", "standby": "ожидание",
            "heat": "обогрев", "cool": "охлаждение", "auto": "авто", "cleaning": "уборка",
            "docked": "на базе", "returning": "едет на базу", "armed_away": "под охраной",
            "armed_home": "под охраной (дома)", "disarmed": "снято с охраны",
            "triggered": "тревога"}


class HANotConnected(RuntimeError):
    pass


class HAError(RuntimeError):
    pass


def normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/api"):
        u = u[:-4]
    parts = urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("адрес должен быть вида http://homeassistant.local:8123")
    if parts.query or parts.fragment:
        raise ValueError("адрес без ?… и #…")
    return u


def _clean(text: str, limit: int = 80) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[: limit - 1] + "…"


def _stem(word: str) -> str:
    """Crude Russian-friendly match: «кухне» ~ «кухня», «спальне» ~ «спальня»."""
    w = word.lower().replace("ё", "е")
    return w if len(w) <= 3 else w[: max(3, len(w) - 2)]


def is_text_like(st: dict) -> bool:
    """Could the state be free text (written by someone else)?"""
    domain = st.get("entity_id", "").split(".", 1)[0]
    value = str(st.get("state", ""))
    if domain in TEXT_DOMAINS:
        return True
    if domain in ENUM_DOMAINS:
        return False
    if _NUM.match(value) or _ISO.match(value) or value in STATE_RU:
        return False
    attrs = st.get("attributes") or {}
    if attrs.get("device_class") == "enum" and value in (attrs.get("options") or []):
        return not _ENUM_WORD.match(value)
    return True


def shown_state(st: dict) -> str:
    value = str(st.get("state", ""))
    if is_text_like(st):
        return f"(текст, {len(value)} симв. — см. ha.details)"
    attrs = st.get("attributes") or {}
    out = STATE_RU.get(value, _clean(value, 40))
    unit = attrs.get("unit_of_measurement")
    if unit and _NUM.match(value):
        out += f" {_clean(unit, 10)}"
    extra = []
    if attrs.get("brightness") is not None and value == "on":
        extra.append(f"яркость {round(int(attrs['brightness']) * 100 / 255)}%")
    if attrs.get("current_temperature") is not None:
        extra.append(f"сейчас {attrs['current_temperature']}°")
    if attrs.get("temperature") is not None and st["entity_id"].startswith(
            ("climate.", "water_heater.")):
        extra.append(f"цель {attrs['temperature']}°")
    if attrs.get("current_position") is not None:
        extra.append(f"положение {attrs['current_position']}%")
    if attrs.get("battery_level") is not None:
        extra.append(f"батарея {attrs['battery_level']}%")
    return out + (f" ({', '.join(extra)})" if extra else "")


class HomeAssistant:
    name = "homeassistant"

    def __init__(self, sessions, secrets_store, *, tz,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.sessions = sessions
        self.secrets = secrets_store
        self.tz = tz  # callable -> IANA name of the user's time zone
        self.transport = transport
        self.token: str | None = None
        self.info: dict = {}  # {"url", "verify_tls", "location_name", "version", ...}
        self.last_error: str | None = None
        self._states: tuple[float, list[dict]] | None = None
        self._areas: tuple[float, dict[str, str]] | None = None
        self._lock = asyncio.Lock()

    # ---------- configuration ----------

    async def load(self) -> None:
        self.token = await self.secrets.get(TOKEN_SECRET)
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

    @property
    def connected(self) -> bool:
        return bool(self.token and self.info.get("url"))

    def status(self) -> dict:
        return {"connected": self.connected, "url": self.info.get("url"),
                "verify_tls": self.info.get("verify_tls", True),
                "location_name": self.info.get("location_name"),
                "version": self.info.get("version"),
                "connected_at": self.info.get("connected_at"),
                "entities": self.info.get("entities"), "last_error": self.last_error}

    async def connect(self, url: str, token: str, verify_tls: bool = True) -> dict:
        """Check the address and token against the server, then store them."""
        url, token = normalize_url(url), (token or "").strip()
        if len(token) < 20 or any(c.isspace() for c in token):
            raise ValueError("токен выглядит не так: скопируйте долгосрочный токен целиком")
        cfg = await self._request("GET", "/api/config", url=url, token=token,
                                  verify=verify_tls)
        states = await self._request("GET", "/api/states", url=url, token=token,
                                     verify=verify_tls)
        await self.secrets.set(TOKEN_SECRET, token)
        self.token = token
        self.info = {"url": url, "verify_tls": verify_tls,
                     "location_name": _clean(cfg.get("location_name", ""), 60),
                     "version": cfg.get("version"), "entities": len(states),
                     "connected_at": datetime.now(UTC).isoformat()}
        await self._save_info()
        self._states, self._areas, self.last_error = None, None, None
        return self.status()

    async def disconnect(self) -> None:
        self.token, self.info = None, {}
        self._states = self._areas = None
        await self.secrets.delete(TOKEN_SECRET)
        await self._save_info()

    # ---------- HTTP ----------

    async def _request(self, method: str, path: str, *, url: str | None = None,
                       token: str | None = None, verify: bool | None = None,
                       raw: bool = False, **kw):
        if url is None:
            if not self.connected:
                raise HANotConnected("Home Assistant не подключён (панель → Система → "
                                     "Home Assistant)")
            url, token = self.info["url"], self.token
            verify = self.info.get("verify_tls", True)
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=self.transport,
                                         verify=verify if verify is not None else True,
                                         follow_redirects=False) as c:
                r = await c.request(method, url + path,
                                    headers={"Authorization": f"Bearer {token}"}, **kw)
        except httpx.TimeoutException as e:
            raise self._fail(f"Home Assistant не ответил за {int(TIMEOUT_S)} с") from e
        except httpx.HTTPError as e:
            msg = str(e) or type(e).__name__
            if isinstance(e, httpx.ConnectError) and "CERTIFICATE" not in msg:
                msg = ("сервер не отвечает — проверьте адрес и порт (обычно 8123) и что Home "
                       "Assistant запущен и доступен с этого компьютера")
            elif "CERTIFICATE_VERIFY_FAILED" in msg:
                msg = ("сертификат HTTPS не прошёл проверку (самоподписанный?) — снимите "
                       "галочку «проверять сертификат» или используйте http://")
            raise self._fail(f"не удалось подключиться к {url}: {msg[:200]}") from e
        if r.status_code == 401:
            raise self._fail("Home Assistant отклонил токен (401): создайте новый "
                             "долгосрочный токен")
        if r.status_code == 404 and path.startswith("/api/states/"):
            raise HAError("такого устройства нет")
        if r.status_code >= 400:
            raise self._fail(f"Home Assistant {r.status_code}: {_clean(r.text, 200)}")
        self.last_error = None
        if raw:
            return r.text
        try:
            return r.json()
        except ValueError as e:
            raise self._fail("Home Assistant вернул не JSON — это точно адрес Home "
                             "Assistant?") from e

    def _fail(self, msg: str) -> HAError:
        self.last_error = msg
        return HAError(msg)

    # ---------- reading ----------

    async def states(self, fresh: bool = False) -> list[dict]:
        async with self._lock:
            now = time.monotonic()
            if not fresh and self._states and now - self._states[0] < STATES_TTL_S:
                return self._states[1]
            data = await self._request("GET", "/api/states")
            self._states = (now, data if isinstance(data, list) else [])
            return self._states[1]

    async def state(self, entity_id: str) -> dict:
        return await self._request("GET", f"/api/states/{quote(entity_id, safe='._')}")

    async def areas(self) -> dict[str, str]:
        """entity_id -> area name (empty when the template API is unavailable)."""
        now = time.monotonic()
        if self._areas and now - self._areas[0] < AREAS_TTL_S:
            return self._areas[1]
        tpl = ("{% for s in states %}{{ s.entity_id }}\t{{ area_name(s.entity_id) or '' }}\n"
               "{% endfor %}")
        out: dict[str, str] = {}
        try:
            text = await self._request("POST", "/api/template", json={"template": tpl},
                                       raw=True)
            for line in text.splitlines():
                eid, _, area = line.partition("\t")
                if eid.strip() and area.strip():
                    out[eid.strip()] = _clean(area, 40)
        except HAError as e:
            log.info("home assistant areas unavailable: %s", e)
        self._areas = (now, out)
        return out

    async def find(self, query: str = "", domain: str = "", area: str = "",
                   limit: int = 60) -> tuple[list[tuple[dict, str]], int]:
        """Entities matching all words of the query (name, id, area). -> (rows, total)."""
        states, areas = await self.states(), await self.areas()
        words = [_stem(w) for w in re.findall(r"\w+", query or "") if w]
        area_stem = [_stem(w) for w in re.findall(r"\w+", area or "")]
        rows = []
        for st in states:
            eid = st.get("entity_id", "")
            if domain and not eid.startswith(domain.strip().lower() + "."):
                continue
            if eid.split(".", 1)[0] in FORBIDDEN_DOMAINS - {"person", "zone"}:
                continue
            a = areas.get(eid, "")
            name = (st.get("attributes") or {}).get("friendly_name") or eid
            hay = f"{name} {eid.replace('_', ' ')} {a}".lower().replace("ё", "е")
            if area_stem and not all(w in a.lower().replace("ё", "е") for w in area_stem):
                continue
            if all(w in hay for w in words):
                rows.append((st, a))
        rows.sort(key=lambda r: (r[1] or "я", r[0]["entity_id"]))
        return rows[:limit], len(rows)

    def line(self, st: dict, area: str = "") -> str:
        attrs = st.get("attributes") or {}
        parts = [st["entity_id"], _clean(attrs.get("friendly_name") or st["entity_id"]),
                 shown_state(st)]
        if area:
            parts.append(f"комната: {area}")
        return " | ".join(parts)

    async def history(self, entity_id: str, hours: int) -> list[dict]:
        start = datetime.now(UTC) - timedelta(hours=hours)
        data = await self._request(
            "GET", f"/api/history/period/{quote(start.isoformat(timespec='seconds'))}",
            params={"filter_entity_id": entity_id, "minimal_response": "",
                    "no_attributes": "", "significant_changes_only": ""})
        return data[0] if data and isinstance(data, list) and data[0] else []

    # ---------- acting ----------

    @staticmethod
    def safe(domain: str, service: str, states: list[dict]) -> str | None:
        """None if the call may run without confirmation, else the reason why not."""
        if service not in SAFE_SERVICES.get(domain, set()):
            return f"{domain}.{service} — только с подтверждением (ha.action)"
        if domain == "cover":
            for st in states:
                if (st.get("attributes") or {}).get("device_class") in ENTRY_COVER_CLASSES:
                    return (f"{st['entity_id']} — ворота/гараж/дверь: только с подтверждением "
                            "(ha.action)")
        return None

    async def call(self, domain: str, service: str, entity_ids: list[str],
                   data: dict | None = None) -> list[dict]:
        if domain in FORBIDDEN_DOMAINS:
            raise HAError(f"службы «{domain}» ассистенту недоступны (это настройки самого "
                          "сервера) — пользователь может сделать это в Home Assistant")
        body = dict(data or {})
        if entity_ids:
            body["entity_id"] = entity_ids
        res = await self._request("POST", f"/api/services/{domain}/{service}", json=body)
        self._states = None  # changed: re-read next time
        return res if isinstance(res, list) else (res or {}).get("changed_states", [])
