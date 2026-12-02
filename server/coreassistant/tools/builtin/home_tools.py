"""Home Assistant tools: see and control the user's smart home.

ha.devices / ha.history are trusted: they show only numbers and known enum states (free
text is hidden, see integrations/homeassistant.is_text_like). ha.details shows everything
and is untrusted. ha.control runs without asking but only for SAFE_SERVICES (checked here
in code); ha.action can call other services and always asks the user (L3).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from coreassistant.integrations.homeassistant import (
    FORBIDDEN_DOMAINS,
    SAFE_DATA_KEYS,
    STATE_RU,
    HAError,
    HANotConnected,
    HomeAssistant,
    _clean,
    is_text_like,
)
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

MAX_ENTITIES = 30
HISTORY_POINTS = 24

_IDS = {"type": "array", "minItems": 1, "maxItems": MAX_ENTITIES,
        "items": {"type": "string", "pattern": r"^[a-z_0-9]+\.[a-z_0-9]+$"},
        "description": "id устройств из ha__devices, например [\"light.kitchen\"]"}


def tools(ha: HomeAssistant) -> list[FunctionTool]:
    def zone() -> ZoneInfo:
        return ZoneInfo(ha.tz())

    async def guarded(fn):
        try:
            return await fn()
        except HANotConnected as e:
            return ToolResult(f"{e}. Скажи пользователю, что Home Assistant не подключён.",
                              is_error=True)
        except (HAError, ValueError) as e:
            return ToolResult(f"Ошибка: {e}", is_error=True)

    async def known(ids: list[str]) -> tuple[list[dict], list[str]]:
        by_id = {s["entity_id"]: s for s in await ha.states()}
        return [by_id[i] for i in ids if i in by_id], [i for i in ids if i not in by_id]

    def changed_lines(changed: list[dict], ids: list[str]) -> str:
        mine = [s for s in changed if s.get("entity_id") in ids]
        if not mine:
            return "Команда принята (новое состояние пока не пришло — проверь через ha__devices)."
        return "Теперь:\n" + "\n".join(ha.line(s) for s in mine)

    async def devices(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            rows, total = await ha.find(args.get("query", ""), args.get("domain", ""),
                                        args.get("area", ""), int(args.get("limit") or 60))
            if not rows:
                areas = sorted(set((await ha.areas()).values()))
                hint = f" Комнаты в Home Assistant: {', '.join(areas)}." if areas else ""
                return ToolResult("Ничего не найдено. Попробуй другое слово, только domain "
                                  "(light, switch, sensor, climate…) или без query." + hint)
            head = (f"Устройства ({len(rows)} из {total}; id | название | состояние | комната)"
                    if total > len(rows) else "Устройства (id | название | состояние | комната)")
            return ToolResult(head + ":\n" + "\n".join(ha.line(s, a) for s, a in rows))
        return await guarded(run)

    async def details(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            st = await ha.state(args["entity_id"])
            attrs = st.get("attributes") or {}
            lines = [f"{st['entity_id']} — {_clean(attrs.get('friendly_name', ''))}",
                     f"состояние: {_clean(st.get('state'), 2000)}",
                     f"изменилось: {_when(st.get('last_changed'), zone())}"]
            for k, v in attrs.items():
                if k in ("friendly_name", "entity_picture", "icon", "supported_features",
                         "attribution", "access_token"):
                    continue
                lines.append(f"{k}: {_clean(v, 300)}")
                if len(lines) > 60:
                    break
            return ToolResult("\n".join(lines))
        return await guarded(run)

    async def history(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            eid, hours = args["entity_id"], int(args.get("hours") or 24)
            found, _ = await known([eid])
            if not found:
                raise ValueError(f"нет устройства {eid} — найди id через ha__devices")
            st = found[0]
            if is_text_like(st):
                raise ValueError("у этого устройства текстовое состояние — смотри ha__details")
            rows = await ha.history(eid, hours)
            unit = (st.get("attributes") or {}).get("unit_of_measurement") or ""
            return ToolResult(_summary(ha.line(st), rows, hours, unit, zone()))
        return await guarded(run)

    async def control(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            domain, service = _split(args["service"])
            ids = list(dict.fromkeys(args["entity_ids"]))
            data = args.get("data") or {}
            bad = sorted(set(data) - SAFE_DATA_KEYS)
            if bad:
                raise ValueError(f"параметры {', '.join(bad)} здесь нельзя — используй ha__action")
            states, missing = await known(ids)
            if missing:
                raise ValueError(f"нет устройств: {', '.join(missing)} — найди id через "
                                 "ha__devices")
            other = [i for i in ids if not i.startswith(domain + ".")]
            if other:
                raise ValueError(f"служба {domain}.{service} не для {', '.join(other)}")
            why = ha.safe(domain, service, states)
            if why:
                raise ValueError(why)
            changed = await ha.call(domain, service, ids, data)
            return ToolResult(f"Выполнено {domain}.{service}. " + changed_lines(changed, ids))
        return await guarded(run)

    async def action(args: dict, ctx: ToolContext) -> ToolResult:
        async def run():
            domain, service = _split(args["service"])
            if domain in FORBIDDEN_DOMAINS:
                raise ValueError(f"службы «{domain}» ассистенту недоступны — это настройки "
                                 "самого Home Assistant")
            ids = list(dict.fromkeys(args.get("entity_ids") or []))
            if ids:
                _, missing = await known(ids)
                if missing:
                    raise ValueError(f"нет устройств: {', '.join(missing)}")
            changed = await ha.call(domain, service, ids, args.get("data") or {})
            return ToolResult(f"Выполнено {domain}.{service}. " + changed_lines(changed, ids))
        return await guarded(run)

    service_prop = {"type": "string", "pattern": r"^[a-z_0-9]+\.[a-z_0-9]+$"}
    return [
        FunctionTool(ToolSpec(
            id="ha.devices", title="Дом: устройства", risk=Risk.READ,
            description="Найти устройства умного дома (Home Assistant) и их состояние: свет, "
                        "розетки, датчики температуры, климат, шторы, замки, пылесос… Поиск по "
                        "словам из названия или комнаты (query), по типу (domain) или комнате "
                        "(area). Вызывай перед управлением, чтобы узнать точные id.",
            input_schema={"type": "object", "properties": {
                "query": {"type": "string", "maxLength": 100,
                          "description": "слова из названия: «кухня свет», «температура»"},
                "domain": {"type": "string", "maxLength": 40,
                           "description": "light, switch, sensor, binary_sensor, climate, "
                                          "cover, lock, media_player, vacuum, scene, script…"},
                "area": {"type": "string", "maxLength": 60, "description": "комната"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200}}}), devices),
        FunctionTool(ToolSpec(
            id="ha.details", title="Дом: подробности устройства", risk=Risk.READ,
            result_trust="untrusted",
            description="Все атрибуты одного устройства Home Assistant, включая текстовые "
                        "состояния (уведомления, сообщения), доступные режимы и пределы.",
            input_schema={"type": "object", "required": ["entity_id"], "properties": {
                "entity_id": {"type": "string", "maxLength": 120}}}), details),
        FunctionTool(ToolSpec(
            id="ha.history", title="Дом: история", risk=Risk.READ,
            description="История одного устройства за N часов: для датчиков — мин/макс/среднее "
                        "и значения по времени, для выключателей, дверей и т.п. — когда менялось "
                        "состояние. «Какая была температура ночью», «когда открывали дверь».",
            input_schema={"type": "object", "required": ["entity_id"], "properties": {
                "entity_id": {"type": "string", "maxLength": 120},
                "hours": {"type": "integer", "minimum": 1, "maximum": 168}}}), history),
        FunctionTool(ToolSpec(
            id="ha.control", title="Дом: управление", risk=Risk.REVERSIBLE,
            description="Обычное управление домом без подтверждения: свет (light.turn_on/"
                        "turn_off/toggle, data: brightness_pct, color_temp_kelvin, rgb_color, "
                        "color_name), розетки (switch.*), климат (climate.set_temperature, data: "
                        "temperature; set_hvac_mode), вентилятор, увлажнитель, медиа (громкость, "
                        "пауза), шторы (cover.open_cover/close_cover/set_cover_position), "
                        "пылесос, сцены (scene.turn_on). Замки, охрана, ворота, гараж, скрипты и "
                        "прочее — через ha__action.",
            input_schema={"type": "object", "required": ["service", "entity_ids"], "properties": {
                "service": {**service_prop, "description": "домен.служба: light.turn_on"},
                "entity_ids": _IDS,
                "data": {"type": "object", "maxProperties": 6,
                         "description": "параметры: {\"brightness_pct\": 40}"}}}), control),
        FunctionTool(ToolSpec(
            id="ha.action", title="Дом: действие с подтверждением", risk=Risk.CONFIRM,
            description="Любая другая служба Home Assistant — только с подтверждением "
                        "пользователя: замки (lock.lock/unlock), охрана "
                        "(alarm_control_panel.*), ворота и гараж (cover.*), скрипты "
                        "(script.turn_on), автоматизации, кнопки (button.press), уведомления "
                        "(notify.*). Перезапуск сервера, дополнения и бэкапы недоступны.",
            input_schema={"type": "object", "required": ["service"], "properties": {
                "service": {**service_prop, "description": "домен.служба: lock.unlock"},
                "entity_ids": {**_IDS, "minItems": 0},
                "data": {"type": "object", "maxProperties": 20}}}), action),
    ]


def _split(service: str) -> tuple[str, str]:
    domain, _, name = str(service).strip().lower().partition(".")
    if not domain or not name:
        raise ValueError("service — в виде домен.служба, например light.turn_on")
    return domain, name


def _when(iso: str | None, z: ZoneInfo) -> str:
    if not iso:
        return "—"
    try:
        return f"{datetime.fromisoformat(iso).astimezone(z):%d.%m %H:%M}"
    except ValueError:
        return str(iso)[:25]


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _fmt(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") if abs(x) < 1000 else f"{x:.0f}"


def _summary(head: str, rows: list[dict], hours: int, unit: str, z: ZoneInfo) -> str:
    title = f"{head}\nИстория за {hours} ч"
    if not rows:
        return title + ": записей нет (история может быть отключена для этого устройства)."
    nums = [(r.get("last_changed"), _num(r.get("state"))) for r in rows]
    values = [(t, v) for t, v in nums if v is not None]
    u = f" {unit}" if unit else ""
    if values and len(values) >= len(rows) / 2:
        vs = [v for _, v in values]
        out = [f"{title}: {len(vs)} значений; мин {_fmt(min(vs))}{u}, макс {_fmt(max(vs))}{u}, "
               f"среднее {_fmt(sum(vs) / len(vs))}{u}, последнее {_fmt(vs[-1])}{u}."]
        step = max(1, len(values) // HISTORY_POINTS)
        picked = values[::step][-HISTORY_POINTS:]
        out.append("По времени: " + "; ".join(f"{_when(t, z)} — {_fmt(v)}" for t, v in picked))
        return "\n".join(out)
    changes = [f"{_when(r.get('last_changed'), z)} — "
               f"{STATE_RU.get(str(r.get('state')), _clean(r.get('state'), 30))}"
               for r in rows[-50:]]
    return f"{title}: смен состояния — {len(rows)}" + (" (последние 50)" if len(rows) > 50
                                                        else "") + ":\n" + "\n".join(changes)
