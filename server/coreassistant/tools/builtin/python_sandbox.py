"""python.run: execute LLM-written Python in a throwaway Docker container.

Replaces the donor's in-process ``exec`` of model-written code (vulnerability S2).
Isolation (docs/ARCHITECTURE.md D.8.4): no network, non-root, read-only root FS,
dropped capabilities, memory/CPU/PID limits, workspace mounted read-only, wall-clock
timeout with ``docker kill``. stdout/stderr come back, plus images: the container gets
an empty writable ``/out`` (outside the workspace); matplotlib figures left open are saved
there automatically, and only real PNG/JPEG files are moved into ``charts/`` afterwards.
"""

import asyncio
import os
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

MAX_OUTPUT = 20_000
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 180
CHARTS_DIR = "charts"
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 5 * 1024 * 1024
OUT = "/out"

# Appended to the model's code: figures it drew but did not save end up in /out.
EPILOGUE = """

# --- CoreAssistant: save open matplotlib figures ---
def _ca_save_figures():
    import os, sys
    if "matplotlib.pyplot" not in sys.modules:
        return
    import matplotlib.pyplot as plt
    def real_image(name):  # the code saved its own chart already
        try:
            with open(os.path.join("/out", name), "rb") as fh:
                head = fh.read(8)
        except OSError:
            return False
        return head == b"\\x89PNG\\r\\n\\x1a\\n" or head[:3] == b"\\xff\\xd8\\xff"
    if any(real_image(f) for f in os.listdir("/out")):
        return
    for i, num in enumerate(plt.get_fignums()[:8], 1):
        plt.figure(num).savefig(f"/out/chart-{i}.png", dpi=120, bbox_inches="tight")
try:
    _ca_save_figures()
except Exception as _ca_e:
    import sys
    print(f"(график не сохранён: {_ca_e})", file=sys.stderr)
"""


def docker_cmd(image: str, workspace: Path, name: str, out: Path | None = None) -> list[str]:
    mounts = ["-v", f"{workspace}:/workspace:ro"]
    if out is not None:
        mounts += ["-v", f"{out}:{OUT}:rw", "-e", f"OUTPUT_DIR={OUT}"]
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        "--network", "none",
        "--memory", "512m", "--memory-swap", "512m", "--cpus", "1", "--pids-limit", "128",
        "--read-only", "--tmpfs", "/tmp:rw,size=64m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        *mounts, "-w", "/workspace",
        image, "python", "-",
    ]


def _is_image(data: bytes) -> str | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    return None


def collect_images(out: Path, workspace: Path, stem: str) -> tuple[list[str], list[str]]:
    """Move real PNG/JPEG files from the run's /out into <workspace>/charts/.
    Returns (saved workspace paths, skipped-file notes). Never follows links."""
    saved, skipped = [], []
    target_dir = Path(workspace) / CHARTS_DIR
    for f in sorted(out.iterdir(), key=lambda x: x.name)[:50]:
        if f.is_symlink() or not f.is_file():
            skipped.append(f"{f.name}: не файл")
            continue
        if len(saved) >= MAX_IMAGES:
            skipped.append(f"{f.name}: больше {MAX_IMAGES} картинок за запуск")
            continue
        size = f.stat().st_size
        if size > MAX_IMAGE_BYTES:
            skipped.append(f"{f.name}: больше {MAX_IMAGE_BYTES // 1048576} МБ")
            continue
        data = f.read_bytes()
        ext = _is_image(data)
        if not ext:
            skipped.append(f"{f.name}: не PNG/JPEG")
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        base = "".join(c if c.isalnum() or c in "-_" else "_" for c in Path(f.name).stem)[:40]
        dest = target_dir / f"{stem}-{base or 'chart'}{ext}"
        dest.write_bytes(data)
        saved.append(f"{CHARTS_DIR}/{dest.name}")
    return saved, skipped


def _staging(workspace: Path) -> Path:
    """One fixed, emptied, world-writable folder next to the workspace (the container user
    is uid 10001; on Linux the host folder must be writable for it). Always the same path:
    Docker Desktop asks for file-sharing permission once per new host folder, so a fresh
    folder per run would mean a prompt per run. Runs are serialized by _RUN_LOCK."""
    out = Path(workspace).parent / "sandbox-out"
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o777)  # noqa: S103 — scratch folder, emptied before and after each run
    _empty(out)
    return out


def _empty(folder: Path) -> None:
    for p in folder.iterdir():
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)


_RUN_LOCK: asyncio.Lock | None = None


def _run_lock() -> asyncio.Lock:
    global _RUN_LOCK
    if _RUN_LOCK is None:
        _RUN_LOCK = asyncio.Lock()
    return _RUN_LOCK


def _run_blocking(cmd: list[str], code: str, timeout: int,
                  name: str) -> tuple[int | None, str, str]:
    err = ""
    for attempt in range(3):
        cname = f"{name}-{attempt}"
        attempt_cmd = [cname if part == name else part for part in cmd]
        try:
            proc = subprocess.run(attempt_cmd, input=code.encode("utf-8"), capture_output=True,
                                  timeout=timeout + 15)  # +15: container start-up
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", cname], capture_output=True, timeout=30)
            subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=30)
            return None, "", ""
        err = proc.stderr.decode("utf-8", "replace")
        # Docker Desktop (Windows) sometimes drops the API connection: "error during
        # connect ... EOF". The container may exist in state "created" (never started).
        # Retry only when we know for sure it never started — otherwise the code may have
        # run already and must not run twice.
        if proc.returncode == 125 and "error during connect" in err:
            state = _container_state(cname)
            if state in ("missing", "created"):
                if state == "created":
                    subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=30)
                if attempt < 2:
                    continue
            else:
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=30)
                err = ("Docker оборвал соединение, состояние запуска неизвестно — повторно код "
                       "не запускался.\n" + err)
        return proc.returncode, proc.stdout.decode("utf-8", "replace"), err
    return 125, "", err


def _container_state(name: str) -> str:
    """'created' | 'running' | 'exited' | ... | 'missing' | 'unknown' (docker not answering)."""
    for _ in range(3):
        p = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}}", name],
                           capture_output=True, timeout=30)
        if p.returncode == 0:
            return p.stdout.decode().strip() or "unknown"
        if b"No such object" in p.stderr or b"No such container" in p.stderr:
            return "missing"
    return "unknown"


def _clip(s: str) -> str:
    return s if len(s) <= MAX_OUTPUT else s[:MAX_OUTPUT] + "\n…(вывод обрезан)"


async def sandbox_status(image: str) -> dict:
    """For the admin panel: is docker reachable and the image built?"""
    if not shutil.which("docker"):
        return {"docker": False, "image": False, "error": "docker не установлен"}

    def check():
        info = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                              capture_output=True, timeout=20)
        if info.returncode != 0:
            return {"docker": False, "image": False,
                    "error": info.stderr.decode("utf-8", "replace")[:300]}
        img = subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                             timeout=20)
        return {"docker": True, "image": img.returncode == 0, "image_name": image,
                "error": None if img.returncode == 0 else
                f"образ не собран: docker build -t {image} sandbox"}

    try:
        return await asyncio.to_thread(check)
    except Exception as e:
        return {"docker": False, "image": False, "error": f"{type(e).__name__}: {e}"}


def make_tool(image: str) -> FunctionTool:
    async def run(args: dict, ctx: ToolContext) -> ToolResult:
        if not shutil.which("docker"):
            return ToolResult("Песочница недоступна: Docker не установлен на сервере",
                              is_error=True)
        timeout = min(int(args.get("timeout_s") or DEFAULT_TIMEOUT), MAX_TIMEOUT)
        name = f"ca-sbx-{uuid.uuid4().hex[:12]}"
        workspace = Path(ctx.workspace)  # already absolute (settings)
        async with _run_lock():
            staging = await asyncio.to_thread(_staging, workspace)
            cmd = docker_cmd(image, workspace, name, staging)
            try:
                # subprocess in a thread: works with any event loop (uvicorn on Windows may
                # use a selector loop without subprocess support).
                code, out, err = await asyncio.to_thread(_run_blocking, cmd,
                                                         args["code"] + EPILOGUE, timeout, name)
                stem = f"{datetime.now():%Y%m%d-%H%M%S}-{name[-4:]}"
                images, skipped = (
                    (await asyncio.to_thread(collect_images, staging, workspace, stem))
                    if code is not None else ([], []))
            finally:
                await asyncio.to_thread(_empty, staging)
        if code is None:
            return ToolResult(f"Код не завершился за {timeout} с и был остановлен", is_error=True)
        if code == 125 or "Unable to find image" in err or "Cannot connect to the Docker" in err:
            return ToolResult(f"Песочница недоступна: {err.strip()[:500]}", is_error=True)
        parts = [f"Код завершения: {code}"]
        if out.strip():
            parts.append(f"stdout:\n{_clip(out)}")
        if err.strip():
            parts.append(f"stderr:\n{_clip(err)}")
        if images:
            links = "\n".join(f"![{Path(p).stem}](#file:{quote(p)})" for p in images)
            parts.append("Графики сохранены. Вставь их в ответ пользователю ровно так, каждую "
                         f"строку отдельно:\n{links}")
        if skipped:
            parts.append("Не взяты из /out: " + "; ".join(skipped))
        return ToolResult("\n\n".join(parts), is_error=code != 0)

    spec = ToolSpec(
        id="python.run", title="Выполнить Python", risk=Risk.DRAFT, timeout_s=MAX_TIMEOUT + 30,
        description=("Выполнить код Python в изолированной песочнице без доступа к сети. "
                     "Доступны numpy, pandas, scipy, matplotlib, openpyxl. Рабочая папка "
                     "смонтирована в /workspace только для чтения (это текущий каталог). "
                     "Результат печатай через print(); возвращаются stdout и stderr. "
                     "Графики: рисуй matplotlib (подписи по-русски, заголовок, оси) — открытые "
                     "фигуры сохраняются сами; или сохраняй PNG в /out. Картинки вернутся "
                     "ссылками для вставки в ответ."),
        input_schema={"type": "object", "required": ["code"], "properties": {
            "code": {"type": "string", "minLength": 1, "maxLength": 20000},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT}}},
    )
    return FunctionTool(spec, run)
