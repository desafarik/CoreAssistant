import io
import uuid
import xml.dom.minidom
import zipfile
from pathlib import Path

import httpx
import pytest

from coreassistant.documents import (
    UnsupportedDocument,
    docx_text,
    file_link,
    file_links,
    linked_files,
    markdown_to_docx,
    pdf_text,
    save_unique,
    text_from_bytes,
)
from coreassistant.tools.builtin import files as file_tools
from coreassistant.tools.builtin import mail_tools, web
from coreassistant.tools.spec import ToolContext
from tests.test_gmail import gm  # noqa: F401 — Gmail on a fake Google
from tests.test_telegram import TOKEN, bot  # noqa: F401


def make_pdf(*lines: str) -> bytes:
    """A real one-page PDF with a text layer (Latin text, standard font)."""
    content = "BT /F1 12 Tf 72 720 Td " + " ".join(
        f"({x}) Tj 0 -16 Td" for x in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
        "<< /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return out


MD = """## Итог
Цена **9 900 ₽** у *Ozon* — [сайт](https://ozon.ru/x?a=1&b=2), см. https://wb.ru/item.
- пункт один
  продолжение
  - вложенный `код`
1. первый

| Магазин | Цена |
|---|--:|
| Ozon | 9 900 |

> цитата

---
```
x = 1 < 2
```
"""


def test_pdf_and_text_extraction():
    pdf = make_pdf("Invoice 42", "Total 9900 RUB")
    text = pdf_text(pdf)
    assert "Invoice 42" in text and "Total 9900 RUB" in text and "[стр. 1]" in text
    assert "Invoice 42" in text_from_bytes(pdf, "scan.bin")  # sniffed by %PDF-
    assert text_from_bytes("привет".encode("cp1251"), "a.txt") == "привет"
    assert text_from_bytes(b"a;b\n1;2", "t.csv") == "a;b\n1;2"
    assert text_from_bytes(b"<p>Hi</p><script>x</script>", "", "text/html") == "Hi"
    for data, name in [(b"\x00\x01\x02", "x.bin"), (b"PK\x03", "old.doc"),
                       (b"not a zip", "x.docx"), (b"%PDF-broken", "x.pdf")]:
        with pytest.raises(UnsupportedDocument):
            text_from_bytes(data, name)


def test_markdown_to_docx_is_valid_and_readable():
    data = markdown_to_docx(MD, "Матрас & сравнение")
    z = zipfile.ZipFile(io.BytesIO(data))
    assert {"[Content_Types].xml", "word/document.xml", "word/styles.xml",
            "word/_rels/document.xml.rels", "_rels/.rels", "docProps/core.xml"} <= set(z.namelist())
    for name in z.namelist():
        xml.dom.minidom.parseString(z.read(name))  # well-formed
    rels = z.read("word/_rels/document.xml.rels").decode()
    assert "https://ozon.ru/x?a=1&amp;b=2" in rels and "https://wb.ru/item" in rels
    doc = z.read("word/document.xml").decode()
    assert "<w:tbl>" in doc and 'w:val="Heading2"' in doc and "<w:b/>" in doc
    text = docx_text(data)
    for part in ("Матрас & сравнение", "Цена 9 900 ₽ у Ozon", "•\tпункт один продолжение",
                 "•\tвложенный код", "1.\tпервый", "Магазин | Цена", "Ozon | 9 900",
                 "цитата", "x = 1 < 2"):
        assert part in text, part


def test_docx_title_not_repeated():
    text = docx_text(markdown_to_docx("# Памятка\n\nТекст", "Памятка"))
    assert text.count("Памятка") == 1 and "Текст" in text
    assert docx_text(markdown_to_docx("# Другое\n\nТекст", "Памятка")).count("Другое") == 1


def test_store_helpers(tmp_path):
    assert save_unique(tmp_path, "up", "../../evil?.txt", b"a") == "up/evil_.txt"
    assert save_unique(tmp_path, "up", "evil?.txt", b"a") == "up/evil_.txt"  # same bytes
    assert save_unique(tmp_path, "up", "evil?.txt", b"b") == "up/evil_ (2).txt"
    link = file_link("documents/Отчёт 1.docx")
    assert link == "[Отчёт 1.docx](#file:documents/%D0%9E%D1%82%D1%87%D1%91%D1%82%201.docx)"
    assert file_links(f"Готово: {link}") == ["documents/Отчёт 1.docx"]
    (tmp_path / ".trash").mkdir()
    (tmp_path / ".trash" / "x.txt").write_text("x")
    text = (f"{file_link('up/evil_.txt')} {file_link('../outside.txt')} "
            f"{file_link('.trash/x.txt')} {file_link('up/missing.txt')}")
    assert [p.name for p in linked_files(tmp_path, text, 10)] == ["evil_.txt"]
    assert linked_files(tmp_path, text, 0) == []


def test_write_docx_tool(tmp_path):
    [tool] = [t for t in file_tools.tools() if t.spec.id == "files.write_docx"]
    ctx = ToolContext(run_id=None, principal="secretary", workspace=tmp_path)
    import asyncio

    r = asyncio.run(tool.invoke({"path": "documents/Сравнение", "title": "Т",
                                 "content": MD}, ctx))
    assert not r.is_error and "(#file:documents/" in r.content
    assert "пункт один" in docx_text((tmp_path / "documents" / "Сравнение.docx").read_bytes())
    r = asyncio.run(tool.invoke({"path": "../x.docx", "content": "x"}, ctx))
    assert r.is_error
    [read] = [t for t in file_tools.tools() if t.spec.id == "files.read"]
    (tmp_path / "scan.pdf").write_bytes(make_pdf())
    r = asyncio.run(read.invoke({"path": "scan.pdf"}, ctx))
    assert "(в PDF нет текста" in r.content or "не читаются" in r.content


async def test_fetch_pdf(monkeypatch):
    pdf = make_pdf("Annual report 2026")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/big.pdf":
            return httpx.Response(200, content=b"%PDF-" + b"0" * (16 * 1024 * 1024),
                                  headers={"content-type": "application/pdf"})
        if req.url.path == "/report":
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        if req.url.path == "/file.pdf":
            return httpx.Response(200, content=pdf,
                                  headers={"content-type": "application/octet-stream"})
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    monkeypatch.setattr(web, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler)))
    for path in ("/report", "/file.pdf"):
        final, text = await web.fetch_text(f"https://example.org{path}", check_address=False)
        assert "Annual report 2026" in text
    with pytest.raises(ValueError, match="Неподдерживаемый"):
        await web.fetch_text("https://example.org/pic", check_address=False)
    with pytest.raises(ValueError, match="PDF больше"):
        await web.fetch_text("https://example.org/big.pdf", check_address=False)


async def test_mail_attachment_tool(gm, tmp_path):  # noqa: F811
    gm.account.fake.attachments["A1"] = make_pdf("Invoice December", "Total 12000")
    [tool] = [t for t in mail_tools.tools(gm) if t.spec.id == "mail.attachment"]
    assert tool.spec.result_trust == "untrusted"
    ctx = ToolContext(run_id=None, principal="secretary", workspace=tmp_path)
    r = await tool.invoke({"message_id": "m1", "filename": "INVOICE"}, ctx)
    assert not r.is_error
    assert "Invoice December" in r.content and "<<<DATA" in r.content
    assert "[invoice.pdf](#file:mail/invoice.pdf)" in r.content
    assert (tmp_path / "mail" / "invoice.pdf").read_bytes().startswith(b"%PDF-")
    r = await tool.invoke({"message_id": "m1", "filename": "nope.xlsx"}, ctx)
    assert r.is_error and "invoice.pdf" in r.content


async def test_telegram_documents_both_ways(bot, tmp_path):  # noqa: F811
    from coreassistant.db.models import Message

    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    bot.workspace = tmp_path
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "Отчёт.docx").write_bytes(b"PK-docx")
    asked = []

    class Acc:
        run_id = uuid.uuid4()

    class Manager:
        tasks = {}

        async def submit(self, chat_id, text, _):
            asked.append(text)
            async with bot.sessions.begin() as s:
                s.add(Message(chat_id=chat_id, role="assistant", run_id=Acc.run_id,
                              content=f"Готово: {file_link('documents/Отчёт.docx')}"))
            return Acc()

    bot.manager = Manager()
    await bot.handle({"message": {"chat": {"id": 42}, "caption": "Что тут?", "document": {
        "file_id": "F1", "file_name": "договор.pdf", "file_size": 2000}}})
    assert (tmp_path / "uploads" / "договор.pdf").read_bytes() == b"OggS-voice-from-user"
    assert asked == ["Что тут?\nФайл: uploads/договор.pdf"]
    texts = [m["text"] for m in bot.api.sent()]
    assert "📎 Получил: uploads/договор.pdf" in texts and "Готово: 📄 Отчёт.docx" in texts
    docs = [p for m, p in bot.api.calls if m == "sendDocument"]
    assert len(docs) == 1 and docs[0]["chat_id"] == 42

    await bot.handle({"message": {"chat": {"id": 42}, "photo": [
        {"file_id": "small", "file_unique_id": "s", "file_size": 900},
        {"file_id": "big", "file_unique_id": "AbC", "file_size": 90000}]}})
    assert (tmp_path / "uploads" / "photo-AbC.jpg").is_file()
    assert asked[-1].startswith("Посмотри это фото") and asked[-1].endswith(
        "Файл: uploads/photo-AbC.jpg")
    assert [p["file_id"] for m, p in bot.api.calls if m == "getFile"][-1] == "big"
    await bot.handle({"message": {"chat": {"id": 7}, "document": {"file_id": "F2"}}})
    assert len(asked) == 2  # strangers are ignored


class FakeOcr:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def image_text(self, data):
        return self._go("image")

    def pdf_text(self, data):
        return self._go("pdf")

    def _go(self, kind):
        from coreassistant.documents.ocr import OcrUnavailable

        self.calls.append(kind)
        if not self.ok:
            raise OcrUnavailable("Tesseract не найден")
        return f"[стр. 1]\nСчёт 1245 ({kind})" if kind == "pdf" else "Счёт 1245"


def png_bytes() -> bytes:
    pytest.importorskip("PIL")
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(buf, "PNG")
    return buf.getvalue()


def test_ocr_routing(monkeypatch, tmp_path):
    from coreassistant.documents import is_image, ocr
    from coreassistant.documents.ocr import NOTE

    fake = FakeOcr()
    monkeypatch.setattr(ocr, "_engine", fake)
    png = png_bytes()
    assert is_image("x.JPG") and is_image(data=png) and is_image(ctype="image/webp")
    assert not is_image("x.svg", "image/svg+xml") and not is_image("a.txt", data=b"hi")
    assert text_from_bytes(png, "photo") == f"{NOTE}\n\nСчёт 1245"
    assert "Счёт 1245 (pdf)" in text_from_bytes(make_pdf(), "scan.pdf")  # no text layer
    assert "Invoice" in text_from_bytes(make_pdf("Invoice"), "a.pdf")  # text layer: no OCR
    assert fake.calls == ["image", "pdf"]
    with pytest.raises(UnsupportedDocument):
        text_from_bytes(png, "p.png", ocr=False)

    monkeypatch.setattr(ocr, "_engine", FakeOcr(ok=False))
    with pytest.raises(UnsupportedDocument, match="распознавание недоступно"):
        text_from_bytes(png, "p.png")

    monkeypatch.setattr(ocr, "_engine", fake)
    [read] = [t for t in file_tools.tools() if t.spec.id == "files.read"]
    (tmp_path / "check.png").write_bytes(png)
    import asyncio

    ctx = ToolContext(run_id=None, principal="secretary", workspace=tmp_path)
    r = asyncio.run(read.invoke({"path": "check.png"}, ctx))
    assert "текст распознан" in r.content and "Счёт 1245" in r.content


def test_ocr_status_when_missing(tmp_path):
    from coreassistant.documents.ocr import Ocr

    st = Ocr(tesseract=str(tmp_path / "nope.exe"), data_dir=tmp_path).status()
    assert st["available"] in (True, False) and ("error" in st)


def _font():
    for f in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(f).is_file():
            return f
    return None


def test_real_tesseract_reads_russian():
    """Runs only where Tesseract with Russian data is installed (dev box, server)."""
    from coreassistant.documents.ocr import Ocr

    pytest.importorskip("PIL")
    root = Path(__file__).resolve().parents[1]
    eng = Ocr(data_dir=root / "data" / "ocr")
    if not eng.available or not _font():
        pytest.skip(f"OCR недоступен: {eng.status()['error'] or 'нет шрифта'}")
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (900, 200), "white")
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(_font(), 34)
    d.text((30, 30), "Счёт № 1245 от 3 декабря 2026 г.", fill="black", font=f)
    d.text((30, 100), "Итого к оплате: 12 450,00 руб.", fill="black", font=f)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    text = eng.image_text(buf.getvalue())
    assert "Счёт № 1245" in text and "12 450,00" in text
    pdf = io.BytesIO()
    img.save(pdf, "PDF", resolution=100)
    assert "Итого к оплате" in eng.pdf_text(pdf.getvalue())


async def test_telegram_sends_charts_as_photos(bot, tmp_path):  # noqa: F811
    from coreassistant.db.models import Message

    await bot.set_token(TOKEN)
    bot.link = {"chat_id": 42}
    bot.workspace = tmp_path
    (tmp_path / "charts").mkdir()
    (tmp_path / "charts" / "c-1.png").write_bytes(b"\x89PNG\r\n\x1a\n0000")

    class Acc:
        run_id = uuid.uuid4()

    class Manager:
        tasks = {}

        async def submit(self, chat_id, text, _):
            async with bot.sessions.begin() as s:
                s.add(Message(chat_id=chat_id, role="assistant", run_id=Acc.run_id,
                              content="Рост в марте:\n![c-1](#file:charts/c-1.png)"))
            return Acc()

    bot.manager = Manager()
    await bot._chat("нарисуй")
    assert bot.api.sent()[-1]["text"] == "Рост в марте:\n🖼 график"
    assert [m for m, _ in bot.api.calls].count("sendPhoto") == 1
    assert "sendDocument" not in [m for m, _ in bot.api.calls]
