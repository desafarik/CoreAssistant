"""Local OCR with Tesseract (photos, screenshots, scanned PDFs). Windows and Linux alike.

The ``tesseract`` program is found via the setting, then PATH (Linux: ``apt install
tesseract-ocr tesseract-ocr-rus``), then the standard Windows install folder. Language
data: ``<data_dir>/ocr`` if it holds ``rus.traineddata`` (the accurate tessdata_best model),
otherwise Tesseract's own tessdata. Images are normalized with Pillow first (EXIF rotation,
grayscale, upscaling small text); PDF pages are rendered with pypdfium2.
"""

import io
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

log = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif"}
WINDOWS_PATHS = (r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                 r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")
LANGS = ("rus", "eng")
PAGE_TIMEOUT_S = 120
MAX_PDF_PAGES = 20
MAX_TOTAL_S = 300
MAX_PIXELS = 60_000_000  # refuse decompression bombs
NOTE = "(текст распознан с изображения — возможны ошибки в отдельных символах)"


class OcrUnavailable(RuntimeError):
    pass


class Ocr:
    def __init__(self, tesseract: str = "", data_dir: Path | None = None, threads: int = 2):
        self.tesseract_setting = tesseract
        self.data_dir = Path(data_dir) if data_dir else None
        self.threads = threads
        self._exe: str | None = None
        self._tessdata: str | None = None
        self._langs: str | None = None
        self._error: str | None = None
        self._checked = False

    # ---------- discovery ----------

    def _find_exe(self) -> str | None:
        cands = [self.tesseract_setting] if self.tesseract_setting else []
        cands.append(shutil.which("tesseract") or "")
        if os.name == "nt":
            cands.extend(WINDOWS_PATHS)
        return next((c for c in cands if c and Path(c).is_file()), None)

    def _list_langs(self, exe: str, tessdata: str | None) -> set[str]:
        cmd = [exe, "--list-langs"] + (["--tessdata-dir", tessdata] if tessdata else [])
        out = subprocess.run(cmd, capture_output=True, timeout=30, check=False,
                             **_no_window()).stdout.decode("utf-8", "replace")
        return {x.strip() for x in out.splitlines()[1:] if x.strip()}

    def check(self) -> None:
        """Resolve the program and languages once (cheap; repeated after a failure)."""
        if self._checked and not self._error:
            return
        self._checked, self._error = True, None
        try:
            import PIL  # noqa: F401
            import pypdfium2  # noqa: F401
        except ImportError as e:
            self._error = f"не установлены пакеты OCR ({e.name}): pip install -e .[ocr]"
            return
        exe = self._find_exe()
        if not exe:
            self._error = ("Tesseract не найден. Linux: apt install tesseract-ocr "
                           "tesseract-ocr-rus; Windows: установщик UB-Mannheim")
            return
        tessdata = None
        if self.data_dir and (self.data_dir / "rus.traineddata").is_file():
            tessdata = str(self.data_dir)
            system = Path(exe).parent / "tessdata"
            for lang in ("eng", "osd"):  # one --tessdata-dir: bring the system ones along
                src = system / f"{lang}.traineddata"
                if src.is_file() and not (self.data_dir / src.name).exists():
                    shutil.copyfile(src, self.data_dir / src.name)
        try:
            have = self._list_langs(exe, tessdata)
        except (OSError, subprocess.SubprocessError) as e:
            self._error = f"Tesseract не запускается: {e}"
            return
        langs = [x for x in LANGS if x in have]
        if "rus" not in langs:
            self._error = ("нет русской модели: Linux — apt install tesseract-ocr-rus; или "
                           "положите rus.traineddata в папку data/ocr")
            return
        self._exe, self._tessdata, self._langs = exe, tessdata, "+".join(langs)

    @property
    def available(self) -> bool:
        self.check()
        return self._error is None

    def status(self) -> dict:
        self.check()
        version = ""
        if self._exe:
            try:
                out = subprocess.run([self._exe, "--version"], capture_output=True, timeout=15,
                                     check=False, **_no_window())
                version = (out.stdout or out.stderr).decode("utf-8", "replace").splitlines()[0]
            except (OSError, subprocess.SubprocessError, IndexError):
                pass
        return {"available": self._error is None, "error": self._error, "program": self._exe,
                "version": version, "languages": self._langs,
                "model": "tessdata_best (data/ocr)" if self._tessdata else "системная"}

    # ---------- recognition ----------

    def _require(self) -> None:
        self.check()
        if self._error:
            raise OcrUnavailable(self._error)

    def _run(self, png: bytes) -> str:
        cmd = [self._exe, "stdin", "stdout", "-l", self._langs, "--psm", "3"]
        if self._tessdata:
            cmd += ["--tessdata-dir", self._tessdata]
        env = {**os.environ, "OMP_THREAD_LIMIT": str(self.threads)}
        try:
            res = subprocess.run(cmd, input=png, capture_output=True, timeout=PAGE_TIMEOUT_S,
                                 check=False, env=env, **_no_window())
        except subprocess.TimeoutExpired as e:
            raise ValueError("распознавание заняло слишком много времени") from e
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", "replace").strip().splitlines()
            raise ValueError(f"Tesseract: {err[-1] if err else res.returncode}")
        return clean(res.stdout.decode("utf-8", "replace"))

    def image_text(self, data: bytes) -> str:
        self._require()
        return self._run(prepare(_open_image(data)))

    def pdf_text(self, data: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
        """OCR of a scanned PDF, page by page (rendered at 300 dpi)."""
        self._require()
        import pypdfium2 as pdfium

        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            raise ValueError(f"не удалось открыть PDF: {e}") from e
        pages, started = [], time.monotonic()
        try:
            total = len(pdf)
            for i in range(min(total, max_pages)):
                if time.monotonic() - started > MAX_TOTAL_S:
                    pages.append(f"…(остановлено по времени на стр. {i + 1} из {total})")
                    break
                page = pdf[i]
                img = page.render(scale=300 / 72).to_pil()
                page.close()
                text = self._run(prepare(img))
                if text:
                    pages.append(f"[стр. {i + 1}]\n{text}")
            if total > max_pages:
                pages.append(f"…(распознаны первые {max_pages} стр. из {total})")
        finally:
            pdf.close()
        return "\n\n".join(pages)


def _no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _open_image(data: bytes):
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as e:
        raise ValueError(f"не удалось открыть картинку: {e}") from e
    return img


def prepare(img) -> bytes:
    """EXIF rotation, grayscale, sensible size → PNG for Tesseract."""
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(img)
    if getattr(img, "is_animated", False):
        img.seek(0)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(bg, img)
    img = img.convert("L")
    side = max(img.size)
    if side < 1400:  # small screenshots/phone crops: upscale so letters are ~30 px high
        k = min(3.0, 2000 / side)
        img = img.resize((int(img.width * k), int(img.height * k)), Image.Resampling.LANCZOS)
    elif side > 5000:
        k = 5000 / side
        img = img.resize((int(img.width * k), int(img.height * k)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def clean(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\f", "\n").splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


# Process-wide engine, configured by the composition root (settings → data/ocr).
_engine = Ocr()


def configure(tesseract: str = "", data_dir: Path | None = None, threads: int = 2) -> Ocr:
    global _engine
    _engine = Ocr(tesseract, data_dir, threads)
    return _engine


def engine() -> Ocr:
    return _engine
