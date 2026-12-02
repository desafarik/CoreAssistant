"""Documents: text out of PDF/DOCX/text bytes (and photos/scans via local OCR), and
Markdown into a DOCX file.

No extra dependencies: PDF via pypdf (already required), DOCX read and written as the
plain Office Open XML zip it is.
"""

from coreassistant.documents.docx import markdown_to_docx
from coreassistant.documents.extract import (
    TEXT_EXTENSIONS,
    UnsupportedDocument,
    docx_text,
    is_image,
    pdf_text,
    scan_text,
    text_from_bytes,
)
from coreassistant.documents.store import (
    FILE_LINK,
    file_link,
    file_links,
    linked_files,
    safe_filename,
    save_unique,
)

__all__ = ["FILE_LINK", "TEXT_EXTENSIONS", "UnsupportedDocument", "docx_text", "file_link",
           "file_links", "is_image", "linked_files", "markdown_to_docx", "pdf_text",
           "safe_filename", "save_unique", "scan_text", "text_from_bytes"]
