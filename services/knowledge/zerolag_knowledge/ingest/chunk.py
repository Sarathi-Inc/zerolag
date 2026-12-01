"""Turn a ParsedDoc into chunks that each carry one exact citation unit.

Docling-parsed documents go through Docling's HybridChunker (configured, not rewritten).
Spreadsheet rows (one chunk each), pypdf pages and plain text use the small block grouper below.
"""

import math
import re
from dataclasses import dataclass
from datetime import date

from docling_core.transforms.chunker.hierarchical_chunker import ChunkingDocSerializer
from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
from docling_core.transforms.serializer.base import BaseSerializerProvider
from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
from docling_core.types.doc import RefItem

from zerolag_knowledge.config import KnowledgeSettings
from zerolag_knowledge.ingest.dates import cap_dated, effective_date
from zerolag_knowledge.ingest.parse import HEADING_SEP, Block, ParsedDoc

CHARS_PER_TOKEN = 4


def count_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


@dataclass
class ChunkDraft:
    text: str
    header: str
    unit_kind: str
    unit_label: str | None
    page: int | None
    tokens: int
    ordinal: int = 0
    effective_date: date | None = None
    # Table chunks: data-row number (1-based, header excluded) -> the page that row is on.
    row_units: dict[str, int] | None = None


class _HeuristicTokenizer(BaseTokenizer):
    """4 characters per token: no model download, no 512-token warning."""

    max_tokens: int = 600

    def count_tokens(self, text: str) -> int:
        return count_tokens(text)

    def get_max_tokens(self) -> int:
        return self.max_tokens

    def get_tokenizer(self):
        return count_tokens  # semchunk accepts a token-counting callable


class _RowsSerializerProvider(BaseSerializerProvider):
    """Serialize tables as Markdown (one line per row) instead of Docling's default
    "row, column = value" sentences, so a table can be split between rows and never inside one."""

    def get_serializer(self, doc):
        return ChunkingDocSerializer(doc=doc, table_serializer=MarkdownTableSerializer())


def _compact(text: str) -> str:
    """Markdown tables come padded to column width; squeeze the padding out."""
    lines = []
    for line in text.split("\n"):
        if line.startswith("|"):
            line = re.sub(r" {2,}", " ", line)
            line = re.sub(r"-{3,}", "---", line)
        lines.append(line)
    return "\n".join(lines)


def _header(title: str, parts: list[str]) -> str:
    path = [p for p in parts if p]
    if path and path[0].strip().lower() == title.strip().lower():
        path = path[1:]
    return "[" + HEADING_SEP.join([title, *path]) + "]"


def chunk(parsed: ParsedDoc, title: str, max_tokens: int | None = None) -> list[ChunkDraft]:
    budget = max_tokens or KnowledgeSettings().chunk_tokens
    if parsed.docling_doc is not None:
        drafts = _chunk_docling(parsed, title, budget)
    else:
        drafts = _chunk_blocks(parsed.blocks, title, budget)
    drafts = [d for d in drafts if d.text.strip()]
    for i, d in enumerate(drafts):
        d.ordinal = i
        if d.row_units is None and d.unit_kind == "page" and d.page is not None:
            d.row_units = _plain_row_units(d.text, d.page)
    for d, when in zip(drafts, cap_dated([effective_date(d.text) for d in drafts]), strict=True):
        d.effective_date = when
    return drafts


_SEPARATOR = re.compile(r"\|(?:\s*:?-{3,}:?\s*\|)+")


def row_lines(text: str) -> list[tuple[str, int | None]]:
    """Every line of the chunk with its data-row number (1-based) when it is a table data line:
    each table's first line is its header and the separator lines are not data."""
    out: list[tuple[str, int | None]] = []
    in_table = False
    n = 0
    for line in text.split("\n"):
        num = None
        if not line.startswith("|"):
            in_table = False
        elif _SEPARATOR.fullmatch(line.strip()):
            pass
        elif not in_table:
            in_table = True
        else:
            n += 1
            num = n
        out.append((line, num))
    return out


def data_rows(text: str) -> list[str]:
    """The data lines of the Markdown tables in a chunk, in row order."""
    return [line for line, num in row_lines(text) if num is not None]


def _plain_row_units(text: str, page: int) -> dict[str, int] | None:
    n = len(data_rows(text))
    return {str(i): page for i in range(1, n + 1)} if n else None


def row_pages(item, n_rows: int, default: int) -> list[int]:
    """The page of each data row of a Docling table. A table on one page is simple. A table that
    continues on the next page has one provenance entry per page, each with its box; a row is on
    the page whose box holds the middle of its cells. Rows with no cell boxes follow the row
    before them."""
    prov = list(getattr(item, "prov", None) or [])
    if len(prov) <= 1:
        return [prov[0].page_no if prov else default] * n_rows
    spans = []
    for p in prov:
        b = p.bbox
        spans.append((min(b.t, b.b), max(b.t, b.b), p.page_no))
    mids: dict[int, list[float]] = {}
    for cell in getattr(getattr(item, "data", None), "table_cells", None) or []:
        b = getattr(cell, "bbox", None)
        if b is not None:
            mids.setdefault(cell.start_row_offset_idx, []).append((b.t + b.b) / 2)
    pages: list[int] = []
    last = min(p.page_no for p in prov)
    for i in range(n_rows):
        ys = mids.get(i + 1)  # row 0 is the header
        if ys:
            y = sum(ys) / len(ys)
            hit = [pg for lo, hi, pg in spans if lo <= y <= hi]
            if hit:
                last = hit[0]
        pages.append(last)
    return pages


# --- Docling ----------------------------------------------------------------------------


def _chunk_docling(parsed: ParsedDoc, title: str, budget: int) -> list[ChunkDraft]:
    from docling.chunking import HybridChunker
    from docling_core.types.doc import TableItem

    doc = parsed.docling_doc
    chunker = HybridChunker(
        tokenizer=_HeuristicTokenizer(max_tokens=budget),
        merge_peers=True,  # merges only chunks that share the same heading path
        repeat_table_header=True,
        serializer_provider=_RowsSerializerProvider(),
    )
    serializer = chunker.serializer_provider.get_serializer(doc=doc)
    out: list[ChunkDraft] = []
    for c in chunker.chunk(doc):
        ctext = _compact(c.text)
        headings = list(c.meta.headings or [])
        label = HEADING_SEP.join(headings) or title
        hdr = _header(title, headings)
        if not parsed.paged:
            out.append(ChunkDraft(ctext, hdr, "section", label, None, count_tokens(ctext)))
            continue
        # A citation is one page. Items on different pages are cited separately, so a
        # table that continues on the next page becomes one chunk per page.
        by_page: dict[int, list[str]] = {}
        row_page: dict[str, list[int]] = {}  # a table line -> the pages it was found on
        for ref in c.meta.doc_items:
            item = RefItem(cref=ref.self_ref).resolve(doc)  # meta items are bare stubs
            page = min((p.page_no for p in item.prov), default=1)
            text = _compact(serializer.serialize(item=item).text)
            if text.strip():
                by_page.setdefault(page, []).append(text)
                if isinstance(item, TableItem):
                    rows = data_rows(text)
                    for line, pg in zip(rows, row_pages(item, len(rows), page), strict=False):
                        row_page.setdefault(line, []).append(pg)
        if len(by_page) <= 1:
            page = next(iter(by_page), 1)
            draft = ChunkDraft(ctext, hdr, "page", str(page), page, count_tokens(ctext))
            draft.row_units = _row_units(ctext, row_page, page)
            out.append(draft)
            continue
        for page in sorted(by_page):
            text = "\n".join(by_page[page])
            draft = ChunkDraft(text, hdr, "page", str(page), page, count_tokens(text))
            draft.row_units = _row_units(text, row_page, page)
            out.append(draft)
    return out


def _row_units(text: str, row_page: dict[str, list[int]], default: int) -> dict[str, int] | None:
    """Row number -> page for a chunk, from the pages found for each table line."""
    rows = data_rows(text)
    if not rows:
        return None
    seen: dict[str, int] = {}
    units: dict[str, int] = {}
    for i, line in enumerate(rows, start=1):
        pages = row_page.get(line) or [default]
        k = seen.get(line, 0)
        seen[line] = k + 1
        units[str(i)] = pages[min(k, len(pages) - 1)]
    return units


# --- blocks (spreadsheets, pypdf, text) -------------------------------------------------


def _split_long(text: str, budget: int) -> list[str]:
    """Split an over-budget paragraph on sentence ends, then on whitespace."""
    limit = budget * CHARS_PER_TOKEN
    pieces: list[str] = []
    current = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        for word_chunk in _hard_wrap(sentence, limit):
            if current and len(current) + 1 + len(word_chunk) > limit:
                pieces.append(current)
                current = word_chunk
            else:
                current = f"{current} {word_chunk}".strip()
    if current:
        pieces.append(current)
    return pieces


def _hard_wrap(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    out, current = [], ""
    for word in text.split():
        if current and len(current) + 1 + len(word) > limit:
            out.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        out.append(current)
    return out


def _chunk_blocks(blocks: list[Block], title: str, budget: int) -> list[ChunkDraft]:
    out: list[ChunkDraft] = []
    group: list[Block] = []

    def flush() -> None:
        if not group:
            return
        first = group[0]
        text = "\n".join(b.text for b in group)
        if first.unit_kind == "sheet_row":
            hdr = _header(title, [first.unit_label.rsplit("!r", 1)[0]])
        else:
            hdr = _header(title, [])
        out.append(
            ChunkDraft(text, hdr, first.unit_kind, first.unit_label, first.page, count_tokens(text))
        )
        group.clear()

    def key(b: Block):
        return b.page

    for block in blocks:
        if block.unit_kind == "sheet_row":  # one chunk per row, cited as Sheet!r<n>
            flush()
            group.append(block)
            flush()
            continue
        pieces = [block]
        if block.unit_kind != "sheet_row" and count_tokens(block.text) > budget:
            pieces = [
                Block(block.kind, t, block.level, block.unit_kind, block.unit_label, block.page)
                for t in _split_long(block.text, budget)
            ]
        for piece in pieces:
            if group and (
                key(piece) != key(group[0])
                or count_tokens("\n".join(b.text for b in group) + "\n" + piece.text) > budget
            ):
                flush()
            group.append(piece)
    flush()
    return out
