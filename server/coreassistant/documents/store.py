"""Saving received files (mail attachments, Telegram documents) into the workspace, and
the `[name](#file:path)` links the assistant gives for them."""

import re
from pathlib import Path
from urllib.parse import quote, unquote

FILE_LINK = re.compile(r"!?\[([^\]\n]*)\]\(#file:([^\s)]+)\)")  # links and images


def safe_filename(name: str, default: str = "file") -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .")
    return name[:120] or default


def save_unique(root: Path, folder: str, name: str, data: bytes) -> str:
    """Write ``data`` to <root>/<folder>/<name>, adding " (2)" etc. on clashes; the same
    bytes already saved under that name are reused. Returns the workspace-relative path."""
    base = Path(root) / folder
    base.mkdir(parents=True, exist_ok=True)
    name = safe_filename(name)
    stem, dot, ext = name.rpartition(".")
    target, i = base / name, 1
    while target.exists():
        if target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data:
            return f"{folder}/{target.name}"
        i += 1
        target = base / (f"{stem} ({i}).{ext}" if dot else f"{name} ({i})")
    target.write_bytes(data)
    return f"{folder}/{target.name}"


def file_link(rel: str) -> str:
    return f"[{rel.rsplit('/', 1)[-1]}](#file:{quote(rel)})"


def file_links(text: str) -> list[str]:
    """Workspace paths of the files linked in a reply."""
    return [unquote(m.group(2)) for m in FILE_LINK.finditer(text or "")]


def linked_files(root: Path, text: str, max_bytes: int) -> list[Path]:
    """Existing workspace files linked in ``text`` (no escapes, no hidden folders)."""
    base = Path(root).resolve()
    out: list[Path] = []
    for rel in dict.fromkeys(file_links(text)):
        target = (base / rel).resolve()
        if base not in target.parents or any(p.startswith(".") for p in Path(rel).parts):
            continue
        if target.is_file() and target.stat().st_size <= max_bytes:
            out.append(target)
    return out
