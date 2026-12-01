"""Turn a ParsedDoc into chunks that each carry one exact citation unit.

Docling-parsed documents go through Docling's HybridChunker (configured, not rewritten).
Spreadsheet rows, pypdf pages and plain text use the small block grouper below.
"""

import math
import re
from dataclasses import dataclass

from docling_core.transforms.chunker.hierarchical_chunker import ChunkingDocSerializer
from docling_core.transforms.chunker.tokenizer.base import BaseTokenizer
from docling_core.transforms.serializer.base import BaseSerializerProvider
from docling_core.transforms.serializer.markdown import MarkdownTableSerializer
from docling_core.types.doc import RefItem

from zerolag_knowledge.config import KnowledgeSettings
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
    return drafts


# --- Docling ----------------------------------------------------------------------------


def _chunk_docling(parsed: ParsedDoc, title: str, budget: int) -> list[ChunkDraft]:
    from docling.chunking import HybridChunker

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
        for ref in c.meta.doc_items:
            item = RefItem(cref=ref.self_ref).resolve(doc)  # meta items are bare stubs
            page = min((p.page_no for p in item.prov), default=1)
            text = _compact(serializer.serialize(item=item).text)
            if text.strip():
                by_page.setdefault(page, []).append(text)
        if len(by_page) <= 1:
            page = next(iter(by_page), 1)
            out.append(ChunkDraft(ctext, hdr, "page", str(page), page, count_tokens(ctext)))
            continue
        for page in sorted(by_page):
            text = "\n".join(by_page[page])
            out.append(ChunkDraft(text, hdr, "page", str(page), page, count_tokens(text)))
    return out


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


def _row_number(label: str) -> str:
    return label.rsplit("!r", 1)[-1]


def _chunk_blocks(blocks: list[Block], title: str, budget: int) -> list[ChunkDraft]:
    out: list[ChunkDraft] = []
    group: list[Block] = []

    def flush() -> None:
        if not group:
            return
        first = group[0]
        text = "\n".join(b.text for b in group)
        if first.unit_kind == "sheet_row":
            sheet = first.unit_label.rsplit("!r", 1)[0]
            a, z = _row_number(first.unit_label), _row_number(group[-1].unit_label)
            rows = f"row {a}" if a == z else f"rows {a}-{z}"
            hdr = _header(title, [sheet, rows])
        else:
            hdr = _header(title, [])
        out.append(
            ChunkDraft(text, hdr, first.unit_kind, first.unit_label, first.page, count_tokens(text))
        )
        group.clear()

    def key(b: Block):
        # Rows group per sheet; pages group per page.
        if b.unit_kind == "sheet_row":
            return b.unit_label.rsplit("!r", 1)[0]
        return b.page

    for block in blocks:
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
