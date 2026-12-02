"""File tools confined to the workspace root.

Ported from CrewAI Hub ``services/file_tools.py``: path confinement, text detection,
limits and PDF/DOCX extraction are kept; the workspace root now comes from the
ToolContext instead of Flask/Android paths. Destructive tools (delete, rename) wait
for approvals and the trash folder (stage 2).
"""

import os
import re
from datetime import datetime
from pathlib import Path, PurePosixPath

from coreassistant.documents import (
    TEXT_EXTENSIONS,
    UnsupportedDocument,
    docx_text,
    file_link,
    is_image,
    markdown_to_docx,
    pdf_text,
    scan_text,
)
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

MAX_FILE_BYTES = 100 * 1024
MAX_LIST_ITEMS = 500
MAX_SEARCH_RESULTS = 200



class PathEscape(ValueError):
    pass


def resolve_safe(root: Path, rel_path: str | None) -> str:
    """Resolve a tool-supplied path inside ``root``. Raises PathEscape on any escape."""
    root_real = os.path.realpath(root)
    if not rel_path or rel_path in (".", ""):
        return root_real
    clean = rel_path.replace("\\", "/")
    joined = os.path.join(root_real, clean)
    real = os.path.realpath(joined)
    if real != root_real and not real.startswith(root_real + os.sep):
        raise PathEscape(f"Путь вне рабочей папки запрещён: {rel_path}")
    if os.path.islink(joined):
        raise PathEscape(f"Симлинки запрещены: {rel_path}")
    return real


def is_text_file(path: str) -> bool:
    if PurePosixPath(path).suffix.lower() in TEXT_EXTENSIONS:
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
        if b"\x00" in head:
            return False
        text_chars = bytes({b for b in head if b not in (10, 13, 9) and 0 < b < 128})
        return not text_chars or len(text_chars) / max(len(head), 1) >= 0.9
    except OSError:
        return False


def _size_hint(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} Б"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} КБ"
    return f"{num_bytes / (1024 * 1024):.1f} МБ"


def read_pdf_text(path: str, max_chars: int = 100_000) -> str:
    try:
        text = pdf_text(path, max_chars)
        if not text.strip():  # a scan: recognize it
            with open(path, "rb") as f:
                text = scan_text(f.read(), "pdf", max_chars)
    except UnsupportedDocument as e:
        return f"Ошибка: {e}"
    return text if text.strip() else "(в PDF нет текста — ни текстового слоя, ни распознаваемого)"


def read_image_text(path: str, max_chars: int = 100_000) -> str:
    try:
        with open(path, "rb") as f:
            text = scan_text(f.read(), "image", max_chars)
    except UnsupportedDocument as e:
        return f"Ошибка: {e}"
    return text if text.strip() else "(на картинке не найден текст)"


def read_docx_text(path: str, max_chars: int = 100_000) -> str:
    try:
        return docx_text(path, max_chars)
    except UnsupportedDocument as e:
        return f"Ошибка: {e}"


def _err(msg: str) -> ToolResult:
    return ToolResult(msg, is_error=True)


# --- tools ------------------------------------------------------------------

def list_files(args: dict, ctx: ToolContext) -> str | ToolResult:
    rel = args.get("path") or ""
    target = resolve_safe(ctx.workspace, rel)
    if not os.path.isdir(target):
        return _err(f"Ошибка: папка не найдена: {rel or '.'}")
    recursive = bool(args.get("recursive", False))
    max_depth = max(1, int(args.get("max_depth") or 2))
    lines = [f"Содержимое: {rel or '.'}"]
    count = 0

    def walk(base: str, depth: int) -> bool:
        nonlocal count
        try:
            entries = sorted(os.scandir(base), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError as e:
            lines.append(f"  [ошибка] {e}")
            return True
        for entry in entries:
            if count >= MAX_LIST_ITEMS:
                lines.append(f"  …и ещё (лимит {MAX_LIST_ITEMS} элементов)")
                return False
            count += 1
            prefix = "  " * (depth + 1)
            if entry.is_dir():
                lines.append(f"{prefix}[папка] {entry.name}/")
                if recursive and depth < max_depth and not walk(entry.path, depth + 1):
                    return False
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"{prefix}[файл] {entry.name} ({_size_hint(size)})")
        return True

    walk(target, 0)
    return "\n".join(lines)


def read_file(args: dict, ctx: ToolContext) -> str | ToolResult:
    path = args["path"]
    target = resolve_safe(ctx.workspace, path)
    if not os.path.isfile(target):
        return _err(f"Ошибка: файл не найден: {path}")
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".pdf":
        return f"Файл: {path} (из PDF извлечён текст)\n```\n{read_pdf_text(target)}\n```"
    if ext == ".docx":
        return f"Файл: {path} (из DOCX извлечён текст)\n```\n{read_docx_text(target)}\n```"
    if is_image(path):
        return f"Файл: {path} (картинка, текст распознан)\n```\n{read_image_text(target)}\n```"
    if not is_text_file(target):
        return _err(f"Ошибка: '{path}' — бинарный или неподдерживаемый файл")
    with open(target, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    total = len(lines)
    start = max(1, int(args.get("start_line") or 1))
    end = int(args.get("end_line") or 0)
    if end and end >= start:
        lines = lines[start - 1:end]
    else:
        lines = lines[start - 1:]
        if sum(len(x) for x in lines) > MAX_FILE_BYTES or total > 5000:
            lines = lines[:5000]
            lines.append(f"\n…(файл больше лимита, строк {total}; читай через start_line/end_line)")
    return f"Файл: {path} (строк {total})\n```\n{''.join(lines)}\n```"


def write_file(args: dict, ctx: ToolContext) -> str | ToolResult:
    path, content = args["path"], args["content"]
    target = resolve_safe(ctx.workspace, path)
    if len(content.encode("utf-8", errors="replace")) > MAX_FILE_BYTES:
        return _err(f"Ошибка: содержимое больше {MAX_FILE_BYTES // 1024} КБ")
    if os.path.isdir(target):
        return _err(f"Ошибка: '{path}' — это папка")
    existed = os.path.exists(target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        f.write(content)
    return f"{'Перезаписан' if existed else 'Создан'} файл: {path} ({len(content)} симв.)"


def append_file(args: dict, ctx: ToolContext) -> str | ToolResult:
    path, content = args["path"], args["content"]
    target = resolve_safe(ctx.workspace, path)
    if not os.path.isfile(target):
        return _err(f"Ошибка: файл не найден: {path}")
    if os.path.getsize(target) + len(content.encode("utf-8", errors="replace")) > MAX_FILE_BYTES:
        return _err(f"Ошибка: итоговый размер превысит {MAX_FILE_BYTES // 1024} КБ")
    with open(target, "a", encoding="utf-8") as f:
        f.write(content)
    return f"Дописан файл: {path} (+{len(content)} симв.)"


MAX_DOCX_SOURCE = 400 * 1024


def write_docx(args: dict, ctx: ToolContext) -> str | ToolResult:
    path, content = args["path"], args["content"]
    if not path.lower().endswith(".docx"):
        path += ".docx"
    target = resolve_safe(ctx.workspace, path)
    if len(content.encode("utf-8", errors="replace")) > MAX_DOCX_SOURCE:
        return _err(f"Ошибка: текст больше {MAX_DOCX_SOURCE // 1024} КБ")
    if os.path.isdir(target):
        return _err(f"Ошибка: '{path}' — это папка")
    existed = os.path.exists(target)
    data = markdown_to_docx(content, (args.get("title") or "").strip())
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "wb") as f:
        f.write(data)
    return (f"{'Перезаписан' if existed else 'Создан'} документ Word: {path} "
            f"({_size_hint(len(data))}). Дай пользователю ссылку для скачивания ровно в таком "
            f"виде: {file_link(path.replace(chr(92), '/'))}")


def create_directory(args: dict, ctx: ToolContext) -> str:
    path = args["path"]
    target = resolve_safe(ctx.workspace, path)
    if os.path.exists(target):
        return f"Папка уже существует: {path}"
    os.makedirs(target, exist_ok=True)
    return f"Создана папка: {path}"


def search_in_files(args: dict, ctx: ToolContext) -> str | ToolResult:
    query = args["query"]
    try:
        pattern = re.compile(query, re.IGNORECASE)
    except re.error as e:
        return _err(f"Ошибка регулярного выражения: {e}")
    base = resolve_safe(ctx.workspace, args.get("path"))
    if not os.path.isdir(base):
        return _err(f"Ошибка: папка не найдена: {args.get('path') or '.'}")
    results: list[str] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            scanned += 1
            if scanned > 20000 or len(results) >= MAX_SEARCH_RESULTS:
                break
            full = os.path.join(dirpath, name)
            if not is_text_file(full):
                continue
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            try:
                with open(full, encoding="utf-8", errors="replace") as f:
                    for i, line in enumerate(f, 1):
                        if pattern.search(line):
                            results.append(f"{rel}:{i}:{line.strip()[:200]}")
                            if len(results) >= MAX_SEARCH_RESULTS:
                                break
            except OSError:
                continue
    if not results:
        return f"Совпадений нет для '{query}' (просмотрено файлов: {scanned})"
    return f"Совпадения по '{query}' ({len(results)}):\n" + "\n".join(results)


def file_info(args: dict, ctx: ToolContext) -> str | ToolResult:
    path = args["path"]
    target = resolve_safe(ctx.workspace, path)
    if not os.path.exists(target):
        return _err(f"Ошибка: не найдено: {path}")
    st = os.stat(target)
    kind = "папка" if os.path.isdir(target) else "файл"
    modified = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    return f"{kind}: {path or '.'}\nразмер: {_size_hint(st.st_size)}\nизменён: {modified}"


TRASH_DIR = ".trash"


def delete_to_trash(args: dict, ctx: ToolContext) -> str | ToolResult:
    """Never deletes for real: moves into .trash/<timestamp>/<original path> (recoverable)."""
    rel = args["path"]
    target = resolve_safe(ctx.workspace, rel)
    root = resolve_safe(ctx.workspace, None)
    if target == root:
        return _err("Запрещено удалять корень рабочей папки")
    if not os.path.exists(target):
        return _err(f"Ошибка: не найдено: {rel}")
    rel_norm = os.path.relpath(target, root).replace(os.sep, "/")
    if rel_norm.split("/")[0] == TRASH_DIR:
        return _err("Файлы в корзине удаляются вручную, не через ассистента")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(root, TRASH_DIR, stamp, rel_norm)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.replace(target, dest)
    return f"Перемещено в корзину: {rel_norm} → {TRASH_DIR}/{stamp}/{rel_norm} (можно восстановить)"


def move_path(args: dict, ctx: ToolContext) -> str | ToolResult:
    src = resolve_safe(ctx.workspace, args["source"])
    dst = resolve_safe(ctx.workspace, args["dest"])
    if not os.path.exists(src):
        return _err(f"Ошибка: не найдено: {args['source']}")
    if os.path.exists(dst):
        return _err(f"Ошибка: уже существует: {args['dest']} (выберите другое имя)")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(src, dst)
    return f"Перемещено: {args['source']} → {args['dest']}"


def copy_file(args: dict, ctx: ToolContext) -> str | ToolResult:
    import shutil
    src = resolve_safe(ctx.workspace, args["source"])
    dst = resolve_safe(ctx.workspace, args["dest"])
    if not os.path.isfile(src):
        return _err(f"Ошибка: файл не найден: {args['source']}")
    if os.path.exists(dst) and not args.get("overwrite"):
        return _err(f"Ошибка: уже существует: {args['dest']} (overwrite=true, чтобы заменить)")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return f"Скопировано: {args['source']} → {args['dest']}"


def _guarded(fn):
    def run(args: dict, ctx: ToolContext):
        try:
            return fn(args, ctx)
        except PathEscape as e:
            return _err(str(e))
        except OSError as e:
            return _err(f"Ошибка файловой системы: {e}")
    return run


_PATH = {"type": "string", "description": "Путь относительно корня рабочей папки"}

SPECS: list[tuple[ToolSpec, object]] = [
    (ToolSpec(id="files.list", title="Список файлов", risk=Risk.READ,
              description="Показать содержимое папки в рабочей папке. path — путь относительно "
                          "корня ('.' или пусто = корень). recursive=true — обойти подпапки.",
              input_schema={"type": "object", "properties": {
                  "path": _PATH, "recursive": {"type": "boolean"},
                  "max_depth": {"type": "integer", "minimum": 1, "maximum": 10}}}),
     list_files),
    (ToolSpec(id="files.read", title="Прочитать файл", risk=Risk.READ,
              description="Прочитать текстовый файл, PDF, DOCX или картинку (фото документа, "
                          "скриншот — текст распознаётся) из рабочей папки. Для больших "
                          "файлов используй start_line/end_line (нумерация с 1).",
              input_schema={"type": "object", "required": ["path"], "properties": {
                  "path": _PATH, "start_line": {"type": "integer", "minimum": 1},
                  "end_line": {"type": "integer", "minimum": 1}}}),
     read_file),
    (ToolSpec(id="files.write", title="Записать файл", risk=Risk.REVERSIBLE,
              description="Создать файл или полностью перезаписать существующий (текст до 100 КБ). "
                          "Промежуточные папки создаются автоматически.",
              input_schema={"type": "object", "required": ["path", "content"], "properties": {
                  "path": _PATH, "content": {"type": "string"}}}),
     write_file),
    (ToolSpec(id="files.write_docx", title="Создать документ Word", risk=Risk.REVERSIBLE,
              description="Сохранить документ Word (.docx) в рабочую папку из текста в "
                          "Markdown: заголовки #, списки, **жирный**, *курсив*, ссылки, "
                          "таблицы | a | b |. title — заголовок документа. Для отчётов, писем, "
                          "сравнений, которые пользователь хочет получить файлом.",
              input_schema={"type": "object", "required": ["path", "content"], "properties": {
                  "path": _PATH, "title": {"type": "string", "maxLength": 300},
                  "content": {"type": "string"}}}),
     write_docx),
    (ToolSpec(id="files.append", title="Дописать в файл", risk=Risk.REVERSIBLE,
              description="Дописать текст в конец существующего файла.",
              input_schema={"type": "object", "required": ["path", "content"], "properties": {
                  "path": _PATH, "content": {"type": "string"}}}),
     append_file),
    (ToolSpec(id="files.mkdir", title="Создать папку", risk=Risk.DRAFT,
              description="Создать папку (включая промежуточные).",
              input_schema={"type": "object", "required": ["path"],
                            "properties": {"path": _PATH}}),
     create_directory),
    (ToolSpec(id="files.search", title="Поиск по файлам", risk=Risk.READ,
              description="Поиск подстроки или регулярного выражения по текстовым файлам. "
                          "Возвращает до 200 совпадений в виде файл:строка:текст.",
              input_schema={"type": "object", "required": ["query"], "properties": {
                  "query": {"type": "string", "minLength": 1}, "path": _PATH}}),
     search_in_files),
    (ToolSpec(id="files.info", title="Информация о файле", risk=Risk.READ,
              description="Размер и дата изменения файла или папки.",
              input_schema={"type": "object", "required": ["path"],
                            "properties": {"path": _PATH}}),
     file_info),
    (ToolSpec(id="files.delete", title="Удалить в корзину", risk=Risk.CONFIRM,
              description="Удалить файл или папку: перемещает в корзину .trash/ (восстановимо). "
                          "Требует подтверждения пользователя.",
              input_schema={"type": "object", "required": ["path"],
                            "properties": {"path": _PATH}}),
     delete_to_trash),
    (ToolSpec(id="files.move", title="Переместить", risk=Risk.REVERSIBLE,
              description="Переместить или переименовать файл/папку внутри рабочей папки. "
                          "Не перезаписывает существующее.",
              input_schema={"type": "object", "required": ["source", "dest"], "properties": {
                  "source": _PATH, "dest": _PATH}}),
     move_path),
    (ToolSpec(id="files.copy", title="Копировать файл", risk=Risk.REVERSIBLE,
              description="Скопировать файл внутри рабочей папки.",
              input_schema={"type": "object", "required": ["source", "dest"], "properties": {
                  "source": _PATH, "dest": _PATH, "overwrite": {"type": "boolean"}}}),
     copy_file),
]


def tools() -> list[FunctionTool]:
    return [FunctionTool(spec, _guarded(fn)) for spec, fn in SPECS]
