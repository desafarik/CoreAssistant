# ruff: noqa: E501 — fixed OOXML boilerplate reads better unwrapped
"""Markdown → .docx without python-docx: the subset the assistant writes (headings,
paragraphs, bold/italic/code, links, bullet and numbered lists, quotes, code blocks,
GFM tables, rules). The result opens in Word, LibreOffice and Google Docs."""

import io
import re
import zipfile
from datetime import UTC, datetime
from xml.sax.saxutils import escape

FONT = "Calibri"

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""

CORE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<dc:title>{title}</dc:title><dc:creator>CoreAssistant</dc:creator>
<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>
</cp:coreProperties>"""


def _style(sid: str, name: str, size: int, *, bold=False, color=None, before=0, after=120,
           based="Normal", italic=False, font=None, indent=None) -> str:
    rpr = f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    if bold:
        rpr += "<w:b/>"
    if italic:
        rpr += "<w:i/>"
    if color:
        rpr += f'<w:color w:val="{color}"/>'
    if font:
        rpr = f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:cs="{font}"/>' + rpr
    ppr = f'<w:spacing w:before="{before}" w:after="{after}"/>'
    if indent:
        ppr += f'<w:ind w:left="{indent}"/>'
    if sid.startswith("Heading") or sid == "Title":
        ppr += "<w:keepNext/>"
    return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
            f'<w:basedOn w:val="{based}"/><w:qFormat/><w:pPr>{ppr}</w:pPr>'
            f"<w:rPr>{rpr}</w:rPr></w:style>")


STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    f'<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" '
    f'w:cs="{FONT}" w:eastAsia="{FONT}"/><w:sz w:val="22"/><w:szCs w:val="22"/>'
    '<w:lang w:val="ru-RU"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
    '<w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    '</w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    '<w:qFormat/></w:style>'
    + _style("Title", "Title", 40, bold=True, after=240)
    + _style("Heading1", "heading 1", 32, bold=True, color="1F3864", before=360)
    + _style("Heading2", "heading 2", 28, bold=True, color="2F5496", before=240)
    + _style("Heading3", "heading 3", 24, bold=True, color="2F5496", before=200)
    + _style("Quote", "Quote", 22, italic=True, color="595959", indent=567)
    + _style("Code", "Code", 19, font="Consolas", after=0)
    + _style("ListPara", "List Paragraph", 22, after=60)
    + '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
    '<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>'
    '<w:style w:type="table" w:styleId="Grid"><w:name w:val="Table Grid"/><w:tblPr>'
    '<w:tblBorders>' + "".join(
        f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="A6A6A6"/>'
        for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    + '</w:tblBorders><w:tblCellMar><w:left w:w="80" w:type="dxa"/>'
    '<w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    "</w:styles>"
)

INLINE = re.compile(r"(\*\*(?P<b>.+?)\*\*|__(?P<b2>.+?)__|`(?P<c>[^`]+)`"
                    r"|\[(?P<lt>[^\]]+)\]\((?P<lu>[^)\s]+)\)"
                    r"|(?<![\w*])\*(?P<i>[^*\n]+?)\*(?![\w*])|(?<!\w)_(?P<i2>[^_\n]+?)_(?!\w)"
                    r"|(?P<url>https?://[^\s<>()\]]+[^\s<>()\].,;:!?»\"']))")


class _Doc:
    def __init__(self):
        self.body: list[str] = []
        self.links: list[str] = []

    def link_id(self, url: str) -> str:
        self.links.append(url)
        return f"rIdL{len(self.links)}"

    # ---------- inline ----------

    def run(self, text: str, *, bold=False, italic=False, code=False, link=False) -> str:
        rpr = ""
        if link:
            rpr += '<w:rStyle w:val="Hyperlink"/>'
        if code:
            rpr += '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
        if bold:
            rpr += "<w:b/>"
        if italic:
            rpr += "<w:i/>"
        return (f"<w:r>{f'<w:rPr>{rpr}</w:rPr>' if rpr else ''}"
                f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>')

    def inline(self, text: str, *, bold=False, italic=False) -> str:
        out, pos = [], 0
        for m in INLINE.finditer(text):
            if m.start() > pos:
                out.append(self.run(text[pos:m.start()], bold=bold, italic=italic))
            g = m.groupdict()
            if g["b"] or g["b2"]:
                out.append(self.inline(g["b"] or g["b2"], bold=True, italic=italic))
            elif g["i"] or g["i2"]:
                out.append(self.inline(g["i"] or g["i2"], bold=bold, italic=True))
            elif g["c"]:
                out.append(self.run(g["c"], code=True, bold=bold))
            elif g["lt"]:
                url = g["lu"]
                runs = self.run(g["lt"], link=True, bold=bold, italic=italic)
                out.append(f'<w:hyperlink r:id="{self.link_id(url)}">{runs}</w:hyperlink>'
                           if re.match(r"^(https?|mailto):", url) else runs)
            else:
                url = g["url"]
                out.append(f'<w:hyperlink r:id="{self.link_id(url)}">'
                           f'{self.run(url, link=True)}</w:hyperlink>')
            pos = m.end()
        if pos < len(text):
            out.append(self.run(text[pos:], bold=bold, italic=italic))
        return "".join(out)

    # ---------- blocks ----------

    def para(self, text: str, style: str | None = None, *, indent: int = 0,
             hanging: int = 0, runs: str | None = None) -> None:
        ppr = f'<w:pStyle w:val="{style}"/>' if style else ""
        if indent:
            ppr += f'<w:ind w:left="{indent}" w:hanging="{hanging}"/>'
        self.body.append(f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}"
                         f"{runs if runs is not None else self.inline(text)}</w:p>")

    def rule(self) -> None:
        self.body.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" '
                         'w:color="A6A6A6"/></w:pBdr></w:pPr></w:p>')

    def code(self, lines: list[str]) -> None:
        for line in lines or [""]:
            self.para("", "Code", runs=self.run(line or " ", code=True))
        self.body.append("<w:p/>")

    def table(self, rows: list[list[str]]) -> None:
        cols = max(len(r) for r in rows)
        width = 9000 // cols
        grid = "".join(f'<w:gridCol w:w="{width}"/>' for _ in range(cols))
        out = [f'<w:tbl><w:tblPr><w:tblStyle w:val="Grid"/><w:tblW w:w="5000" w:type="pct"/>'
               f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>"]
        for i, row in enumerate(rows):
            out.append("<w:tr>" + ('<w:trPr><w:tblHeader/></w:trPr>' if i == 0 else ""))
            for c in range(cols):
                cell = row[c] if c < len(row) else ""
                shade = '<w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/>' if i == 0 else ""
                out.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>'
                           f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr>'
                           f"{self.inline(cell, bold=i == 0)}</w:p></w:tc>")
            out.append("</w:tr>")
        out.append("</w:tbl>")
        self.body.append("".join(out))
        self.body.append("<w:p/>")


def _cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
LIST = re.compile(r"^(\s*)([-*+•]|\d+[.)])\s+(.*)$")


def _blocks(doc: _Doc, md: str) -> None:
    lines = md.replace("\r\n", "\n").split("\n")
    i, para = 0, []

    def flush() -> None:
        if para:
            doc.para(" ".join(x.strip() for x in para))
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            flush()
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            doc.code(lines[i + 1:j])
            i = j + 1
            continue
        if not s:
            flush()
            i += 1
            continue
        if m := re.match(r"^(#{1,6})\s+(.*?)\s*#*$", s):
            flush()
            doc.para(m.group(2), f"Heading{min(len(m.group(1)), 3)}")
            i += 1
            continue
        if re.match(r"^([-*_])(\s*\1){2,}$", s):
            flush()
            doc.rule()
            i += 1
            continue
        if "|" in s and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1]):
            flush()
            rows = [_cells(s)]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            doc.table(rows)
            continue
        if s.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            doc.para(" ".join(q for q in quote if q), "Quote")
            continue
        if m := LIST.match(line):
            flush()
            level = min(len(m.group(1).replace("\t", "    ")) // 2, 4)
            marker = m.group(2)
            bullet = "•" if not marker[0].isdigit() else marker.rstrip(")").rstrip(".") + "."
            text = m.group(3)
            i += 1
            while (i < len(lines) and lines[i].strip() and not LIST.match(lines[i])
                   and lines[i].startswith("  ") and not lines[i].strip().startswith("|")):
                text += " " + lines[i].strip()
                i += 1
            runs = doc.run(f"{bullet}\t") + doc.inline(text)
            doc.para("", "ListPara", indent=360 + 360 * (level + 1), hanging=360, runs=runs)
            continue
        para.append(line)
        i += 1
    flush()


def markdown_to_docx(markdown: str, title: str = "") -> bytes:
    doc = _Doc()
    if title:
        doc.para(title, "Title")
        # the same title repeated as the first heading of the text: keep one
        first = re.match(r"\s*#{1,6}\s+(.+?)\s*#*\s*(\n|$)", markdown)
        if first and first.group(1).strip(" *").casefold() == title.strip().casefold():
            markdown = markdown[first.end():]
    _blocks(doc, markdown)
    body = "".join(doc.body) or "<w:p/>"
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<w:body>{body}<w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/>"
        '<w:pgMar w:top="1134" w:right="850" w:bottom="1134" w:left="1418" w:header="709" '
        'w:footer="709" w:gutter="0"/></w:sectPr></w:body></w:document>')
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/styles" Target="styles.xml"/>']
    for n, url in enumerate(doc.links, 1):
        rels.append(f'<Relationship Id="rIdL{n}" Type="http://schemas.openxmlformats.org/'
                    f'officeDocument/2006/relationships/hyperlink" '
                    f'Target="{escape(url, {chr(34): "&quot;"})}" TargetMode="External"/>')
    rels.append("</Relationships>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("docProps/core.xml", CORE.format(
            title=escape(title), now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")))
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/_rels/document.xml.rels", "".join(rels))
    return buf.getvalue()
