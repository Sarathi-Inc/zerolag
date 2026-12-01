"""Chunks not worth an extraction call: repeated headers/footers, contents lists, stubs, dupes."""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable

MIN_CHARS = 40
REPEAT_SHARE = 0.5
_TOC_LINE = re.compile(r"^.{2,}?(\.{2,}|…+|\s{2,}|\s)\s*\d{1,4}\s*$")
_DOTS = re.compile(r"(\.{3,}|…+)\s*\d{1,4}\s*$")


def _norm_line(line: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", line.strip().lower()))


def _lines(text: str) -> list[str]:
    return [ln for ln in (_norm_line(x) for x in text.splitlines()) if len(ln) >= 4]


def doc_repeats(chunks: Iterable) -> set[str]:
    """Normalised lines that appear on at least half of a document's pages (headers, footers)."""
    pages: dict[object, set[str]] = {}
    for c in chunks:
        key = c.page if getattr(c, "page", None) is not None else ("ord", c.ordinal)
        pages.setdefault(key, set()).update(_lines(c.text))
    if len(pages) < 2:
        return set()
    counts = Counter(ln for lines in pages.values() for ln in lines)
    need = max(2, REPEAT_SHARE * len(pages))
    return {ln for ln, n in counts.items() if n >= need}


def text_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", text.strip().lower())
    return hashlib.sha256(norm.encode()).hexdigest()


def _is_toc(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    hits = sum(1 for ln in lines if _DOTS.search(ln))
    return hits / len(lines) >= 0.6


def should_skip(chunk, *, doc_repeats: set[str] | frozenset[str] = frozenset(), seen=None) -> bool:
    """True if the chunk adds nothing to extract.

    `seen` is an optional set of text hashes shared across a run: a chunk whose normalised text
    was already seen is skipped, and a new one is added to the set.
    """
    text = chunk.text or ""
    if len(re.sub(r"\s", "", text)) < MIN_CHARS:
        return True
    if _is_toc(text):
        return True
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if doc_repeats and lines and all(_norm_line(ln) in doc_repeats for ln in lines):
        return True
    if seen is not None:
        h = text_hash(text)
        if h in seen:
            return True
        seen.add(h)
    return False
