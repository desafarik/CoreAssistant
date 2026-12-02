"""Uploads into the workspace (uploads/) and downloads of workspace files.

The body is the raw file (no multipart): ``POST /api/v1/files?name=report.csv``.
"""

import mimetypes
import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from coreassistant.api.deps import AuthDevice, State
from coreassistant.api.rest.approvals import actor
from coreassistant.tools.builtin.files import PathEscape, resolve_safe

router = APIRouter(prefix="/api/v1", tags=["files"])
MAX_UPLOAD = 25 * 1024 * 1024
MAX_DOWNLOAD = 100 * 1024 * 1024
UPLOADS = "uploads"


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .")
    return name[:120] or "file"


@router.post("/files", status_code=201)
async def upload(request: Request, state: State, device: AuthDevice,
                 name: str = Query(min_length=1, max_length=255)):
    folder = state.settings.resolved_workspace() / UPLOADS
    folder.mkdir(parents=True, exist_ok=True)
    fname = safe_name(name)
    target = folder / fname
    stem, dot, ext = fname.rpartition(".")
    i = 1
    while target.exists():
        i += 1
        target = folder / (f"{stem} ({i}).{ext}" if dot else f"{fname} ({i})")
    size = 0
    try:
        with target.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, f"файл больше {MAX_UPLOAD // 1048576} МБ")
                f.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if size == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(422, "пустой файл")
    rel = f"{UPLOADS}/{target.name}"
    await state.audit.write(actor(device), "file_upload", target=rel, details={"size": size})
    return {"path": rel, "name": target.name, "size": size}


@router.get("/files")
async def list_uploads(state: State, _: AuthDevice):
    folder = state.settings.resolved_workspace() / UPLOADS
    items = []
    if folder.is_dir():
        for p in sorted(folder.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file():
                st = p.stat()
                items.append({"path": f"{UPLOADS}/{p.name}", "name": p.name, "size": st.st_size,
                              "modified_at": datetime.fromtimestamp(st.st_mtime, UTC).isoformat()})
    return {"items": items[:200]}


def _locate(root: Path, path: str) -> tuple[Path, str]:
    try:
        target = Path(resolve_safe(root, path))
    except PathEscape as e:
        raise HTTPException(400, str(e)) from e
    rel = target.relative_to(Path(root).resolve()).as_posix()
    if any(part.startswith(".") for part in rel.split("/")) or not target.is_file():
        raise HTTPException(404, "файл не найден")
    if target.stat().st_size > MAX_DOWNLOAD:
        raise HTTPException(413, f"файл больше {MAX_DOWNLOAD // 1048576} МБ")
    return target, rel


@router.get("/files/download")
async def download(state: State, device: AuthDevice,
                   path: str = Query(min_length=1, max_length=500)):
    """A file from the workspace (documents the assistant made, uploads). Hidden folders
    such as .trash are not served."""
    target, rel = _locate(state.settings.resolved_workspace(), path)
    await state.audit.write(actor(device), "file_download", target=rel)
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media, filename=target.name)
