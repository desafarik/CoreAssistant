from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from coreassistant.api.state import AppState
from coreassistant.auth.tokens import authenticate
from coreassistant.db.models import Device


def get_state(request: Request) -> AppState:
    return request.app.state.core


State = Annotated[AppState, Depends(get_state)]


async def current_device(state: State,
                         authorization: Annotated[str | None, Header()] = None) -> Device:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    device = await authenticate(state.sessions, token)
    if device is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing device token",
                            headers={"WWW-Authenticate": "Bearer"})
    return device


AuthDevice = Annotated[Device, Depends(current_device)]


async def admin_device(device: AuthDevice) -> Device:
    if device.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")
    return device


AdminDevice = Annotated[Device, Depends(admin_device)]
