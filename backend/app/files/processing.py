"""File validation and text extraction.

Supported: PDF (text layer), DOCX, TXT/MD, CSV, XLSX, HTML, JSON. Images and scanned PDFs need OCR, which is a
pluggable engine not configured by default: those files are stored but reported as ``needs_ocr`` instead of
silently producing empty text.

Uploaded content is data, never instructions: extracted text is passed downstream as untrusted input.
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePath

from app.core.exceptions import InvalidInputError

ALLOWED: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_ZIP_BASED = {".docx", ".xlsx"}
_TEXT_BASED = {".txt", ".md", ".csv", ".json", ".html", ".htm"}


@dataclass
class ExtractedDocument:
    text: str
    pages: list[dict] = field(default_factory=list)  # [{page, start, end}] character offsets into text
    tables: list[list[list[str]]] = field(default_factory=list)
    status: str = "processed"  # processed | needs_ocr | failed
    warnings: list[str] = field(default_factory=list)


def safe_filename(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    cleaned = "".join(ch for ch in base if ch.isalnum() or ch in "._- ").strip()[:200]
    return cleaned or "upload"


def validate_upload(filename: str, data: bytes, max_bytes: int) -> tuple[str, str]:
    """Validate size, extension and magic bytes. Returns (safe_filename, content_type)."""
    if not data:
        raise InvalidInputError("Empty file")
    if len(data) > max_bytes:
        raise InvalidInputError(f"File exceeds limit of {max_bytes} bytes")
    name = safe_filename(filename)
    ext = PurePath(name).suffix.lower()
    if ext not in ALLOWED:
        raise InvalidInputError(f"Unsupported file type '{ext or 'none'}'",
                                details={"allowed": sorted(ALLOWED)})
    head = data[:8]
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise InvalidInputError("File content is not a PDF")
    if ext in _ZIP_BASED and not head.startswith(b"PK"):
        raise InvalidInputError("File content is not an Office Open XML document")
    if ext == ".png" and not head.startswith(b"\x89PNG"):
        raise InvalidInputError("File content is not a PNG image")
    if ext in (".jpg", ".jpeg") and not head.startswith(b"\xff\xd8"):
        raise InvalidInputError("File content is not a JPEG image")
    if ext in _TEXT_BASED:
        if b"\x00" in data[:4096]:
            raise InvalidInputError("Text file contains binary content")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidInputError("Text files must be UTF-8") from exc
    return name, ALLOWED[ext]


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in ("script", "style"):
            self._skip += 1
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.parts.append(data)


def extract_text(filename: str, data: bytes) -> ExtractedDocument:
    ext = PurePath(filename).suffix.lower()
    try:
        if ext == ".pdf":
            return _pdf(data)
        if ext == ".docx":
            return _docx(data)
        if ext == ".xlsx":
            return _xlsx(data)
        if ext == ".csv":
            rows = list(csv.reader(io.StringIO(data.decode("utf-8"))))
            return ExtractedDocument(text="\n".join(", ".join(r) for r in rows), tables=[rows])
        if ext in (".html", ".htm"):
            p = _HTMLText()
            p.feed(data.decode("utf-8"))
            return ExtractedDocument(text=_normalize_ws("".join(p.parts)))
        if ext == ".json":
            return ExtractedDocument(text=json.dumps(json.loads(data.decode("utf-8")), indent=2))
        if ext in (".txt", ".md"):
            return ExtractedDocument(text=data.decode("utf-8"))
        if ext in (".png", ".jpg", ".jpeg"):
            return ExtractedDocument(text="", status="needs_ocr",
                                     warnings=["Image text extraction requires an OCR engine, which is not configured."])
    except InvalidInputError:
        raise
    except Exception as exc:  # parser failures are reported, not hidden
        return ExtractedDocument(text="", status="failed", warnings=[f"Parsing failed: {type(exc).__name__}"])
    return ExtractedDocument(text="", status="failed", warnings=[f"No extractor for {ext}"])


def _normalize_ws(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines()]
    out, blank = [], False
    for ln in lines:
        if not ln:
            if not blank:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()


def _pdf(data: bytes) -> ExtractedDocument:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    text, pages = "", []
    for i, page in enumerate(reader.pages, start=1):
        t = (page.extract_text() or "").strip()
        start = len(text)
        text += t + "\n\n"
        pages.append({"page": i, "start": start, "end": start + len(t)})
    if not text.strip():
        return ExtractedDocument(text="", pages=pages, status="needs_ocr",
                                 warnings=["PDF has no text layer (scanned). OCR engine not configured."])
    return ExtractedDocument(text=text.strip(), pages=pages)


def _docx(data: bytes) -> ExtractedDocument:
    import docx

    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs]
    tables = []
    for t in d.tables:
        rows = [[c.text for c in r.cells] for r in t.rows]
        tables.append(rows)
        parts.extend(" | ".join(r) for r in rows)
    return ExtractedDocument(text=_normalize_ws("\n".join(parts)), tables=tables)


def _xlsx(data: bytes) -> ExtractedDocument:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts, tables = [], []
    for ws in wb.worksheets:
        rows = [["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)]
        tables.append(rows)
        parts.append(f"# Sheet: {ws.title}")
        parts.extend(", ".join(r) for r in rows)
    return ExtractedDocument(text="\n".join(parts), tables=tables)
