"""python.run: execute LLM-written Python in a throwaway Docker container.

Replaces the donor's in-process ``exec`` of model-written code (vulnerability S2).
Isolation (docs/ARCHITECTURE.md D.8.4): no network, non-root, read-only root FS,
dropped capabilities, memory/CPU/PID limits, workspace mounted read-only, wall-clock
timeout with ``docker kill``. Only stdout/stderr come back.
"""

import asyncio
import shutil
import subprocess
import uuid
from pathlib import Path

from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

MAX_OUTPUT = 20_000
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 180


def docker_cmd(image: str, workspace: Path, name: str) -> list[str]:
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        "--network", "none",
        "--memory", "512m", "--memory-swap", "512m", "--cpus", "1", "--pids-limit", "128",
        "--read-only", "--tmpfs", "/tmp:rw,size=64m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "-v", f"{workspace}:/workspace:ro", "-w", "/workspace",
        image, "python", "-",
    ]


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
        cmd = docker_cmd(image, Path(ctx.workspace), name)  # already absolute (settings)
        # subprocess in a thread: works with any event loop (uvicorn on Windows may use
        # a selector loop without subprocess support).
        code, out, err = await asyncio.to_thread(_run_blocking, cmd, args["code"], timeout, name)
        if code is None:
            return ToolResult(f"Код не завершился за {timeout} с и был остановлен", is_error=True)
        if code == 125 or "Unable to find image" in err or "Cannot connect to the Docker" in err:
            return ToolResult(f"Песочница недоступна: {err.strip()[:500]}", is_error=True)
        parts = [f"Код завершения: {code}"]
        if out.strip():
            parts.append(f"stdout:\n{_clip(out)}")
        if err.strip():
            parts.append(f"stderr:\n{_clip(err)}")
        return ToolResult("\n\n".join(parts), is_error=code != 0)

    spec = ToolSpec(
        id="python.run", title="Выполнить Python", risk=Risk.DRAFT, timeout_s=MAX_TIMEOUT + 30,
        description=("Выполнить код Python в изолированной песочнице без доступа к сети. "
                     "Доступны numpy, pandas, scipy, matplotlib, openpyxl. Рабочая папка "
                     "смонтирована в /workspace только для чтения (это текущий каталог). "
                     "Результат печатай через print(); возвращаются stdout и stderr."),
        input_schema={"type": "object", "required": ["code"], "properties": {
            "code": {"type": "string", "minLength": 1, "maxLength": 20000},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT}}},
    )
    return FunctionTool(spec, run)
