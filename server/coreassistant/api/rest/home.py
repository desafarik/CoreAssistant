"""Smart home for the phone app: overview and one-tap switches (any authenticated device).

``GET /api/v1/home`` — summary text and switchable devices by room.
``POST /api/v1/home/toggle`` ``{"entity_id"}`` — toggle a light/switch/fan/humidifier, run a
scene, open/close a non-entry cover. Only what the assistant may do without confirmation
(HomeAssistant.safe): locks, alarms, gates and garages are not switchable from here.
``POST /api/v1/home/lights_off`` — every light that is on.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from coreassistant.api.deps import AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.integrations.homeassistant import HAError, HomeAssistant, shown_state

router = APIRouter(prefix="/api/v1/home", tags=["home"])

SWITCHABLE = ("light", "switch", "fan", "humidifier", "cover", "scene")
ON_STATES = {"on", "open", "opening", "playing"}


class ToggleIn(BaseModel):
    entity_id: str = Field(min_length=3, max_length=200)


def _home(state) -> HomeAssistant:
    if state.home is None or not state.home.connected:
        raise HTTPException(409, "Home Assistant не подключён (панель → «Система»)")
    return state.home


def _service(domain: str, st: dict) -> str:
    if domain == "scene":
        return "turn_on"
    return "toggle"


@router.get("")
async def overview(state: State, _: AuthDevice):
    if state.home is None or not state.home.connected:
        return {"connected": False, "summary": "", "devices": [], "lights_on": 0}
    home = state.home
    try:
        text, lights = await home.summary()
        states, areas = await home.states(), await home.areas()
    except HAError as e:
        raise HTTPException(502, str(e)) from e
    devices = []
    for st in states:
        eid = st.get("entity_id", "")
        domain = eid.split(".", 1)[0]
        if domain not in SWITCHABLE or st.get("state") in ("unavailable", "unknown"):
            continue
        if HomeAssistant.safe(domain, _service(domain, st), [st]):
            continue  # needs confirmation: not a one-tap switch
        attrs = st.get("attributes") or {}
        devices.append({"entity_id": eid, "domain": domain,
                        "name": (attrs.get("friendly_name") or eid)[:60],
                        "area": areas.get(eid, ""), "state": shown_state(st),
                        "on": st.get("state") in ON_STATES})
    devices.sort(key=lambda d: (d["area"] or "я", d["domain"] != "light", d["name"]))
    return {"connected": True, "summary": text, "devices": devices, "lights_on": len(lights),
            "location": home.info.get("location_name") or ""}


@router.post("/toggle")
async def toggle(body: ToggleIn, state: State, device: AuthDevice):
    home = _home(state)
    st = await home.state(body.entity_id)
    if not st:
        raise HTTPException(404, "нет такого устройства")
    domain = body.entity_id.split(".", 1)[0]
    service = _service(domain, st)
    why = HomeAssistant.safe(domain, service, [st]) if domain in SWITCHABLE else "не переключается"
    if why:
        raise HTTPException(403, f"{why} — попросите ассистента в чате")
    try:
        await home.call(domain, service, [body.entity_id])
    except HAError as e:
        raise HTTPException(502, str(e)) from e
    await state.audit.write(actor(device), "tool_call", target=f"{domain}.{service}",
                            status="done", details={"entities": [body.entity_id], "via": "app"})
    fresh = await home.state(body.entity_id) or st
    return {"entity_id": body.entity_id, "state": shown_state(fresh),
            "on": fresh.get("state") in ON_STATES}


@router.post("/lights_off")
async def lights_off(state: State, device: AuthDevice):
    home = _home(state)
    try:
        _, lights = await home.summary()
        if lights:
            await home.call("light", "turn_off", lights)
    except HAError as e:
        raise HTTPException(502, str(e)) from e
    if lights:
        await state.audit.write(actor(device), "tool_call", target="light.turn_off",
                                status="done", details={"entities": lights, "via": "app"})
    return {"turned_off": len(lights)}
