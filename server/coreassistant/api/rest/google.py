"""Google account (admin): OAuth client, sign-in, status, calendar check.

The OAuth callback is the one unauthenticated route besides the panel itself: the
browser arrives from Google without our bearer token. It is protected by the random,
single-use ``state`` issued to an admin a few minutes earlier.
"""

import html
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from coreassistant.api.deps import AdminDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.integrations.gmail import Gmail
from coreassistant.integrations.google import (
    CALLBACK_PATH,
    Calendar,
    GoogleError,
    GoogleNotConnected,
)

router = APIRouter(tags=["google"])


class ClientIn(BaseModel):
    client_id: str = Field(min_length=10, max_length=300)
    client_secret: str = Field(min_length=4, max_length=300)


@router.get("/api/v1/admin/google")
async def status(state: State, _: AdminDevice):
    return state.google.status()


@router.put("/api/v1/admin/google/client")
async def set_client(body: ClientIn, state: State, admin: AdminDevice):
    try:
        st = await state.google.set_client(body.client_id, body.client_secret)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await state.audit.write(actor(admin), "secret", target="google_oauth_client", status="set")
    return st


@router.delete("/api/v1/admin/google/client")
async def delete_client(state: State, admin: AdminDevice):
    st = await state.google.set_client(None)
    await state.audit.write(actor(admin), "secret", target="google_oauth_client",
                            status="deleted")
    return st


@router.post("/api/v1/admin/google/auth-url")
async def auth_url(request: Request, state: State, _: AdminDevice):
    # Same host the admin uses; Google accepts loopback redirects for desktop clients only,
    # so sign-in must be done from the computer running the server (127.0.0.1 / localhost).
    base = str(request.base_url).rstrip("/")
    host = request.url.hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(409, "подключать Google нужно с этого компьютера: откройте панель "
                                 "по адресу http://127.0.0.1:<порт>/ui/")
    try:
        return {"url": state.google.auth_url(base + CALLBACK_PATH)}
    except GoogleNotConnected as e:
        raise HTTPException(409, str(e)) from e


@router.delete("/api/v1/admin/google/connection")
async def disconnect(state: State, admin: AdminDevice):
    await state.google.disconnect()
    await state.audit.write(actor(admin), "google", status="disconnected")
    return state.google.status()


@router.post("/api/v1/admin/google/test")
async def test(state: State, _: AdminDevice):
    cal = Calendar(state.google)
    out: dict = {"ok": True, "events_7d": None, "next": [], "mail": None}
    if state.google.has("calendar"):
        start = datetime.now(cal.zone()).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            items = await cal.events(start, start + timedelta(days=7), limit=100)
        except (GoogleError, GoogleNotConnected) as e:
            raise HTTPException(502, f"календарь: {e}") from e
        out["events_7d"] = len(items)
        out["next"] = [cal.line(e).split(" | ", 1)[1] for e in items[:3]]
    if state.google.has("mail"):
        try:
            total, _ = await Gmail(state.google).digest_lines(limit=0)
        except (GoogleError, GoogleNotConnected) as e:
            raise HTTPException(502, f"почта: {e}") from e
        out["mail"] = f"непрочитанных за сутки — {total}."
    if out["events_7d"] is None and out["mail"] is None:
        raise HTTPException(409, "нет доступа ни к календарю, ни к почте")
    return out


def _page(title: str, text: str, ok: bool) -> HTMLResponse:
    color = "#1a7f37" if ok else "#c62828"
    body = (f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
            "<body style='font-family:system-ui,sans-serif;max-width:560px;margin:60px auto;"
            "padding:0 16px;line-height:1.5'>"
            f"<h2 style='color:{color}'>{html.escape(title)}</h2><p>{html.escape(text)}</p>"
            "<p><a href='/ui/#system'>Вернуться в панель</a></p></body>")
    return HTMLResponse(body, status_code=200 if ok else 400, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.get(CALLBACK_PATH, include_in_schema=False)
async def callback(request: Request, state: State):
    q = request.query_params
    try:
        email = await state.google.finish(q.get("state") or "", q.get("code"), q.get("error"))
    except ValueError as e:
        return _page("Ссылка недействительна", str(e), False)
    except GoogleError as e:
        return _page("Google не подключён", str(e), False)
    await state.audit.write("admin", "google", target=email or "", status="connected")
    return _page("Google подключён", f"Аккаунт {email or '(без адреса)'} подключён. "
                                     "Эту вкладку можно закрыть.", True)
