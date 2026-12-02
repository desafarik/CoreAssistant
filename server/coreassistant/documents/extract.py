"""Text out of documents given as bytes (mail attachments, Telegram files, web PDFs).
Photos and scanned PDFs (no text layer) go through local OCR when it is installed."""

import io
import xml.etree.ElementTree as ET
import zipfile
from pathlib import PurePosixPath

MAX_CHARS = 100_000
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

TEXT_EXTENSIONS = {
    ".md", ".txt", ".text", ".html", ".htm", ".css", ".js", ".mjs", ".cjs",
    ".json", ".jsonc", ".csv", ".tsv", ".xml", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".py", ".sh", ".bat", ".ps1", ".sql", ".svg", ".ts",
    ".jsx", ".tsx", ".vue", ".svelte", ".java", ".kt", ".kts", ".c", ".h",
    ".cpp", ".hpp", ".go", ".rs", ".rb", ".php", ".swift", ".scss", ".less",
    ".eml", ".log", ".rtf",
}


class UnsupportedDocument(ValueError):
    pass


def _cut(text: str, max_chars: int) -> str:
    return text[:max_chars] + "\n…(обрезано)" if len(text) > max_chars else text


def pdf_text(data: bytes | str, max_chars: int = MAX_CHARS) -> str:
    """Text layer of a PDF (bytes or a path). Scans without a text layer give ''."""
    from pypdf import PdfReader

    src = io.BytesIO(data) if isinstance(data, bytes) else data
    try:
        reader = PdfReader(src)
    except Exception as e:  # noqa: BLE001 — pypdf raises many error types on bad files
        raise UnsupportedDocument(f"не удалось открыть PDF: {e}") from e
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as e:  # noqa: BLE001
            raise UnsupportedDocument("PDF защищён паролем") from e
    pages: list[str] = []
    for i, page in enumerate(reader.pages, 1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:  # noqa: BLE001, S112 — skip a broken page, keep the rest
            continue
        if text:  # a scan has no text layer: '' overall, not just page markers
            pages.append(f"[стр. {i}]\n{text}")
        if sum(len(p) for p in pages) >= max_chars:
            break
    return _cut("\n\n".join(pages), max_chars)


def docx_text(data: bytes | str, max_chars: int = MAX_CHARS) -> str:
    """Paragraphs and table rows of a .docx (bytes or a path)."""
    src = io.BytesIO(data) if isinstance(data, bytes) else data
    try:
        with zipfile.ZipFile(src) as zf:
            xml_data = zf.read("word/document.xml")
    except KeyError as e:
        raise UnsupportedDocument("файл не похож на .docx (нет word/document.xml)") from e
    except (zipfile.BadZipFile, OSError) as e:
        raise UnsupportedDocument(f"не удалось открыть DOCX: {e}") from e
    try:
        root = ET.fromstring(xml_data)
    except ET.ParseError as e:
        raise UnsupportedDocument(f"ошибка разбора DOCX: {e}") from e

    def para(p) -> str:
        return "".join(t.text or "" for t in p.iter(W + "t"))

    lines: list[str] = []
    body = root.find(W + "body")
    for node in (body if body is not None else root):
        if node.tag == W + "p":
            lines.append(para(node))
        elif node.tag == W + "tbl":
            for tr in node.iter(W + "tr"):
                cells = [" ".join(para(p) for p in tc.iter(W + "p")).strip()
                         for tc in tr.iter(W + "tc")]
                lines.append(" | ".join(cells))
    return _cut("\n".join(lines).strip(), max_chars)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def looks_textual(data: bytes) -> bool:
    head = data[:8192]
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        if e.start > len(head) - 4:  # a multibyte char cut by the 8 KB slice
            return True
    try:
        head.decode("cp1251")
        return True
    except UnicodeDecodeError:
        return False


def scan_text(data: bytes, kind: str, max_chars: int = MAX_CHARS) -> str:
    """OCR of an image ("image") or a scanned PDF ("pdf"); raises UnsupportedDocument."""
    from coreassistant.documents.ocr import NOTE, OcrUnavailable, engine

    try:
        text = engine().image_text(data) if kind == "image" else engine().pdf_text(data)
    except OcrUnavailable as e:
        what = "картинки" if kind == "image" else "сканы PDF (нет текстового слоя)"
        raise UnsupportedDocument(f"{what} не читаются: распознавание недоступно — {e}") from e
    except ValueError as e:
        raise UnsupportedDocument(str(e)) from e
    return f"{NOTE}\n\n{_cut(text, max_chars)}" if text.strip() else ""


def is_image(name: str = "", ctype: str = "", data: bytes = b"") -> bool:
    from coreassistant.documents.ocr import IMAGE_EXTENSIONS

    head = data[:12]
    return (PurePosixPath(name.lower()).suffix in IMAGE_EXTENSIONS
            or ctype.lower().startswith("image/") and "svg" not in ctype.lower()
            or head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n"
            or head[:4] == b"RIFF" and head[8:12] == b"WEBP")


def text_from_bytes(data: bytes, name: str = "", ctype: str = "",
                    max_chars: int = MAX_CHARS, ocr: bool = True) -> str:
    """Text of a PDF, DOCX, HTML, plain-text document or (with OCR) an image or a scan.
    Raises UnsupportedDocument. An empty result means the file has no text at all."""
    ext = PurePosixPath(name.lower()).suffix
    ctype = ctype.lower()
    if ext == ".pdf" or "pdf" in ctype or data[:5] == b"%PDF-":
        text = pdf_text(data, max_chars)
        return text if text.strip() or not ocr else scan_text(data, "pdf", max_chars)
    if is_image(name, ctype, data):
        if not ocr:
            raise UnsupportedDocument("картинки без распознавания не читаются")
        return scan_text(data, "image", max_chars)
    if ext == ".docx" or "wordprocessingml" in ctype:
        return docx_text(data, max_chars)
    if ext in (".doc", ".xls", ".ppt") or "msword" in ctype:
        raise UnsupportedDocument("старые форматы Office (.doc/.xls/.ppt) не читаются — "
                                  "пересохраните как .docx/.xlsx")
    if ext in (".html", ".htm") or "html" in ctype:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(_decode(data), "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return _cut(soup.get_text("\n", strip=True), max_chars)
    if ext in TEXT_EXTENSIONS or ctype.startswith("text/") or looks_textual(data):
        return _cut(_decode(data), max_chars)
    raise UnsupportedDocument(f"не умею читать файлы {ext or ctype or 'этого типа'}")
