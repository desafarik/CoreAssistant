"""Entry point of the ``api`` process (FastAPI).

Run: ``uvicorn coreassistant.main_api:app --host 127.0.0.1``
(bind to localhost or the Tailscale address only — never 0.0.0.0 on a public host, ADR-001)
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from coreassistant import __version__
from coreassistant.api.rest import (
    admin,
    alarms,
    approvals,
    chats,
    files,
    google,
    health,
    home,
    homeassistant,
    mcp_admin,
    memory,
    monitors,
    pairing,
    research,
    runs,
    tasks,
    ui,
    vitals,
    voice,
)
from coreassistant.api.state import build_state, close_state
from coreassistant.api.ws import session
from coreassistant.config import Settings, get_settings
from coreassistant.llm.gateway import Gateway


def create_app(settings: Settings | None = None, *, gateway: Gateway | None = None,
               create_schema: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = await build_state(settings or get_settings(), gateway=gateway,
                                  create_schema=create_schema)
        app.state.core = state
        try:
            yield
        finally:
            await close_state(state)

    app = FastAPI(title="CoreAssistant", version=__version__, lifespan=lifespan)
    app.include_router(health.router)
    app.include_router(chats.router)
    app.include_router(runs.router)
    app.include_router(admin.router)
    app.include_router(approvals.router)
    app.include_router(mcp_admin.router)
    app.include_router(memory.router)
    app.include_router(tasks.router)
    app.include_router(research.router)
    app.include_router(files.router)
    app.include_router(voice.router)
    app.include_router(google.router)
    app.include_router(homeassistant.router)
    app.include_router(monitors.router)
    app.include_router(pairing.router)
    app.include_router(home.router)
    app.include_router(vitals.router)
    app.include_router(alarms.router)
    app.include_router(session.router)
    app.include_router(ui.router)
    return app


app = create_app()
