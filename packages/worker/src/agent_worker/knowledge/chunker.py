"""`chunker-v1`: structure-aware chunking (ADR 0008 §2).

* Chunks never cross a heading: each section (a heading and the text under it)
  is chunked on its own, and every chunk records its heading path, such as
  `("Refund policy", "Exceptions")`.
* Within a section, paragraphs are packed into chunks of about `target`
  tokens. A paragraph longer than that is split on sentences, then on words.
* Consecutive chunks of a section overlap by about `overlap` tokens, so a fact
  that straddles a boundary is still found whole in one of them.
* Deterministic: the same blocks always give the same chunks. Changing any of
  this needs a new version name, because chunks are stored per version.

Token counts are an approximation (words and punctuation), good enough for
sizing. Embedding models apply their own limits (#79).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from platform_db.knowledge import Chunk

from .parser import Block

CHUNKER_VERSION = "chunker-v1"
_TOKEN = re.compile(r"\w+|[^\w\s]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def count_tokens(text: str) -> int:
    return len(_TOKEN.findall(text))


def _pieces(text: str, limit: int) -> list[str]:
    """Split one paragraph into pieces of at most `limit` tokens."""
    if count_tokens(text) <= limit:
        return [text]
    pieces: list[str] = []
    current: list[str] = []
    for sentence in _SENTENCE.split(text):
        for part in _words(sentence, limit) if count_tokens(sentence) > limit else [sentence]:
            if current and count_tokens(" ".join([*current, part])) > limit:
                pieces.append(" ".join(current))
                current = []
            current.append(part)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _words(text: str, limit: int) -> list[str]:
    words, out, current = text.split(), [], []
    for word in words:
        if current and count_tokens(" ".join([*current, word])) > limit:
            out.append(" ".join(current))
            current = []
        current.append(word)
    if current:
        out.append(" ".join(current))
    return out


def _tail(text: str, tokens: int) -> str:
    """Roughly the last `tokens` tokens of `text`, cut at a word boundary."""
    if tokens <= 0:
        return ""
    words = text.split()
    kept: list[str] = []
    for word in reversed(words):
        if count_tokens(" ".join([word, *kept])) > tokens:
            break
        kept.insert(0, word)
    return " ".join(kept)


def chunk(blocks: Sequence[Block], *, target: int = 500, overlap: int = 50) -> list[Chunk]:
    if target <= 0 or not 0 <= overlap < target:
        raise ValueError("need target > 0 and 0 <= overlap < target")
    chunks: list[Chunk] = []
    path: list[tuple[int, str]] = []  # (level, heading) of the open sections
    section: list[tuple[str, int | None]] = []  # (paragraph, page)

    def close_section() -> None:
        if not section:
            return
        headings = tuple(h for _, h in path)
        current: list[str] = []
        page: int | None = None
        previous = ""
        for paragraph, para_page in section:
            for piece in _pieces(paragraph, target - overlap):
                if current and count_tokens(" ".join([*current, piece])) > target:
                    previous = _emit(current, headings, page)
                    current = [_tail(previous, overlap)] if overlap else []
                    current = [c for c in current if c]
                    page = para_page
                if page is None:
                    page = para_page
                current.append(piece)
        if current:
            _emit(current, headings, page)
        section.clear()

    def _emit(parts: list[str], headings: tuple[str, ...], page: int | None) -> str:
        text = "\n".join(parts) if len(parts) > 1 else parts[0]
        chunks.append(Chunk(len(chunks), text, headings, page, count_tokens(text)))
        return parts[-1]

    for block in blocks:
        if block.heading_level is not None:
            close_section()
            while path and path[-1][0] >= block.heading_level:
                path.pop()
            path.append((block.heading_level, block.text))
        else:
            section.append((block.text, block.page))
    close_section()
    return chunks
