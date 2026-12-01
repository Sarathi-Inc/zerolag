"""Parse a file into blocks with exact citation units.

Docling parses PDF, DOCX, HTML, Markdown and images (OCR on, RapidOCR on onnxruntime);
pypdf is the fallback for PDFs Docling cannot read; spreadsheets (XLSX/CSV) are read
directly, one block per row.
"""

import csv
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zerolag_knowledge.config import KnowledgeSettings

HEADING_SEP = " › "
MIN_PAGE_CHARS = 20  # a page with fewer readable characters counts as "little text"

DOCLING_SUFFIXES = {
    ".pdf",
    ".docx",
    ".html",
    ".htm",
    ".md",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
}
PAGED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
SHEET_SUFFIXES = {".xlsx", ".csv"}
SUPPORTED_SUFFIXES = DOCLING_SUFFIXES | SHEET_SUFFIXES | {".txt"}


@dataclass
class Block:
    kind: str  # heading | text | table | table_row
    text: str
    level: int | None = None
    unit_kind: str = "section"  # page | section | sheet_row
    unit_label: str | None = None
    page: int | None = None


@dataclass
class ParsedDoc:
    blocks: list[Block]
    quality: str = "ok"  # ok | low
    pages: int = 0
    engine: str = "docling"  # docling | pypdf | sheet | text
    docling_doc: Any = field(default=None, repr=False)
    paged: bool = False


class ParseError(Exception):
    pass


_lock = threading.Lock()
_converter = None


def _cache_dir() -> Path:
    path = Path(KnowledgeSettings().model_cache_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_converter():
    """One shared Docling converter. Models are downloaded once under the cache dir."""
    global _converter
    with _lock:
        if _converter is None:
            os.environ.setdefault("HF_HOME", str(_cache_dir() / "hf"))
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import (
                PdfPipelineOptions,
                RapidOcrOptions,
            )
            from docling.document_converter import (
                DocumentConverter,
                ImageFormatOption,
                PdfFormatOption,
            )

            opts = PdfPipelineOptions(
                do_ocr=True,
                do_table_structure=True,
                # Pinned: the default "auto" picks Apple's OCR on macOS and other engines
                # elsewhere. RapidOCR (Apache-2.0) on onnxruntime behaves the same everywhere.
                ocr_options=RapidOcrOptions(backend="onnxruntime"),
            )
            opts.accelerator_options.device = "cpu"
            _converter = DocumentConverter(
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=opts),
                    InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts),
                }
            )
        return _converter


def parse(path: str | Path) -> ParsedDoc:
    path = Path(path)
    suffix = path.suffix.lower()
    try:
        if suffix in SHEET_SUFFIXES:
            return _parse_sheet(path)
        if suffix == ".txt":
            return _parse_text(path)
        if suffix in DOCLING_SUFFIXES:
            try:
                return _parse_docling(path)
            except Exception:
                if suffix == ".pdf":
                    return _parse_pdf_fallback(path)
                raise
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(str(exc)) from exc
    raise ParseError(f"Unsupported file type {suffix}")


# --- Docling ----------------------------------------------------------------------------


def _item_page(item) -> int | None:
    prov = getattr(item, "prov", None)
    return min(p.page_no for p in prov) if prov else None


def _parse_docling(path: Path) -> ParsedDoc:
    from docling_core.types.doc import SectionHeaderItem, TableItem, TitleItem

    result = get_converter().convert(str(path))
    doc = result.document
    paged = path.suffix.lower() in PAGED_SUFFIXES
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []  # (heading level, text); a title is level 0

    def section_label() -> str | None:
        return HEADING_SEP.join(t for _, t in stack) or None

    for item, _tree_level in doc.iterate_items():
        page = _item_page(item)
        if isinstance(item, (TitleItem, SectionHeaderItem)):
            text = (item.text or "").strip()
            if not text:
                continue
            level = 0 if isinstance(item, TitleItem) else max(getattr(item, "level", 1), 1)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text))
            kind = "heading"
        elif isinstance(item, TableItem):
            text = item.export_to_markdown(doc=doc).strip()
            if not text:
                continue
            kind, level = "table", None
        else:
            text = (getattr(item, "text", "") or "").strip()
            if not text:
                continue
            kind, level = "text", None
        if paged:
            blocks.append(Block(kind, text, level, "page", str(page or 1), page or 1))
        else:
            blocks.append(Block(kind, text, level, "section", section_label(), None))

    pages = len(doc.pages) if paged else 0
    quality = "ok"
    if paged:
        chars: dict[int, int] = dict.fromkeys(range(1, pages + 1), 0)
        for b in blocks:
            chars[b.page or 1] = chars.get(b.page or 1, 0) + len(b.text)
        if any(n < MIN_PAGE_CHARS for n in chars.values()):
            quality = "low"
    return ParsedDoc(blocks, quality, pages, "docling", doc, paged)


# --- pypdf fallback ---------------------------------------------------------------------


def _parse_pdf_fallback(path: Path) -> ParsedDoc:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    blocks: list[Block] = []
    low = False
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if len(text) < MIN_PAGE_CHARS:
            low = True
        for para in [p.strip() for p in text.split("\n\n") if p.strip()]:
            blocks.append(Block("text", para, None, "page", str(number), number))
    if not blocks:
        raise ParseError("no text")
    return ParsedDoc(blocks, "low" if low else "ok", len(reader.pages), "pypdf", None, True)


# --- plain text -------------------------------------------------------------------------


def _parse_text(path: Path) -> ParsedDoc:
    raw = path.read_text(encoding="utf-8", errors="replace")
    blocks = [
        Block("text", p.strip(), None, "section", None, None)
        for p in raw.split("\n\n")
        if p.strip()
    ]
    if not blocks:
        raise ParseError("empty")
    return ParsedDoc(blocks, "ok", 0, "text", None, False)


# --- spreadsheets -----------------------------------------------------------------------


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _rows_to_blocks(sheet: str, rows) -> list[Block]:
    """rows: iterable of (row_number, list of cell values); row 1 is the header."""
    header: list[str] = []
    out: list[Block] = []
    for number, values in rows:
        cells = [_cell(v) for v in values]
        if number == 1:
            header = cells
            continue
        parts = []
        for i, val in enumerate(cells):
            if not val:
                continue
            name = header[i] if i < len(header) and header[i] else f"Column {i + 1}"
            parts.append(f"{name}: {val}")
        if parts:
            out.append(
                Block("table_row", " | ".join(parts), None, "sheet_row", f"{sheet}!r{number}", None)
            )
    return out


def _parse_sheet(path: Path) -> ParsedDoc:
    blocks: list[Block] = []
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
            blocks = _rows_to_blocks("Sheet1", enumerate(csv.reader(fh), start=1))
    else:
        from openpyxl import load_workbook

        wb = load_workbook(path, data_only=True, read_only=True)
        try:
            for ws in wb.worksheets:
                blocks += _rows_to_blocks(
                    ws.title,
                    ((i, list(r)) for i, r in enumerate(ws.iter_rows(values_only=True), 1)),
                )
        finally:
            wb.close()
    if not blocks:
        raise ParseError("empty")
    return ParsedDoc(blocks, "ok", 0, "sheet", None, False)
