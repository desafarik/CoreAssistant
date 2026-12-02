"""Built-in web panel (/ui): static files served by the api process.

No build step: plain HTML/CSS/JS in coreassistant/api/ui/. The page itself is public
(it contains no data); every API call it makes needs a device token.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse

UI_DIR = Path(__file__).resolve().parents[1] / "ui"

# Everything from our own origin only; no inline scripts, no third-party resources.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
           "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}

router = APIRouter(include_in_schema=False)


@router.get("/")
async def root():
    return RedirectResponse("/ui/")


@router.get("/ui")
async def ui_redirect():
    return RedirectResponse("/ui/")


@router.get("/ui/")
async def ui_index():
    return FileResponse(UI_DIR / "index.html", media_type="text/html; charset=utf-8",
                        headers=HEADERS)


@router.get("/ui/app.js")
async def ui_js():
    return FileResponse(UI_DIR / "app.js", media_type="text/javascript; charset=utf-8",
                        headers=HEADERS)


@router.get("/ui/app.css")
async def ui_css():
    return FileResponse(UI_DIR / "app.css", media_type="text/css; charset=utf-8",
                        headers=HEADERS)
