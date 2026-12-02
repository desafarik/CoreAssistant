"""Home Assistant (admin): address + long-lived token, status, check, disconnect."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.integrations.homeassistant import HAError, HANotConnected

router = APIRouter(tags=["homeassistant"])


class ConnectIn(BaseModel):
    url: str = Field(min_length=8, max_length=300)
    token: str = Field(min_length=20, max_length=2000)
    verify_tls: bool = True


@router.get("/api/v1/admin/homeassistant")
async def status(state: State, _: AdminDevice):
    return state.home.status()


@router.put("/api/v1/admin/homeassistant")
async def connect(body: ConnectIn, state: State, admin: AdminDevice):
    try:
        st = await state.home.connect(body.url, body.token, body.verify_tls)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except HAError as e:
        raise HTTPException(502, str(e)) from e
    await state.audit.write(actor(admin), "secret", target="homeassistant_token", status="set")
    return st


@router.delete("/api/v1/admin/homeassistant")
async def disconnect(state: State, admin: AdminDevice):
    await state.home.disconnect()
    await state.audit.write(actor(admin), "secret", target="homeassistant_token",
                            status="deleted")
    return state.home.status()


@router.post("/api/v1/admin/homeassistant/test")
async def test(state: State, _: AdminDevice):
    try:
        states = await state.home.states(fresh=True)
        areas = await state.home.areas()
    except (HAError, HANotConnected) as e:
        raise HTTPException(502, str(e)) from e
    domains: dict[str, int] = {}
    for st in states:
        d = st.get("entity_id", "").split(".", 1)[0]
        domains[d] = domains.get(d, 0) + 1
    top = sorted(domains.items(), key=lambda x: -x[1])[:8]
    return {"entities": len(states), "areas": sorted(set(areas.values())),
            "domains": [f"{d}: {n}" for d, n in top]}
