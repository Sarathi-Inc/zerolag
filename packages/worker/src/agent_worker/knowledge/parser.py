"""Turning an uploaded file into structured text (ADR 0008 §2).

`TikaParser` sends the file to an Apache Tika server (`PUT /rmeta/xml`) and
reads the XHTML it returns, for the document and any embedded documents, into
**blocks**: headings with their level, paragraphs, list items and table cells,
with page numbers where the format has pages (Tika marks PDF pages with
`<div class="page">`). Untrusted files are parsed only inside Tika, never in
platform processes.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Protocol


class ParserUnavailable(Exception):
    """The parser couldn't be reached or failed on its side. Worth retrying."""


class DocumentNotParseable(Exception):
    """The file can't be parsed (unsupported, corrupt or encrypted). Not worth retrying."""


@dataclass(frozen=True)
class Block:
    text: str
    heading_level: int | None = None  # 1-6 for headings, None for body text
    page: int | None = None


@dataclass
class Document:
    blocks: list[Block] = field(default_factory=list)
    media_type: str | None = None


class Parser(Protocol):
    async def parse(
        self, data: bytes, *, media_type: str | None = None, filename: str | None = None
    ) -> Document: ...


class TikaParser:
    def __init__(self, url: str = "http://127.0.0.1:9998", *, timeout: float = 120.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout

    async def parse(
        self, data: bytes, *, media_type: str | None = None, filename: str | None = None
    ) -> Document:
        items = await asyncio.to_thread(self._request, data, media_type, filename)
        # Tika answers 200 and reports a failed parse in the metadata.
        failure = items[0].get("tk:exception:container-exception") if items else None
        if failure:
            first_line = str(failure).splitlines()[0][:300]
            raise DocumentNotParseable(f"Tika can't parse this file: {first_line}")
        doc = Document(media_type=items[0].get("Content-Type") if items else media_type)
        for item in items:  # the document, then any embedded documents
            doc.blocks.extend(blocks_from_xhtml(item.get("tk:content") or ""))
        return doc

    def _request(self, data: bytes, media_type: str | None, filename: str | None) -> list[dict]:
        headers = {"Accept": "application/json"}
        if media_type:
            headers["Content-Type"] = media_type
        if filename:
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.url}/rmeta/xml", data=data, headers=headers, method="PUT"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (415, 422):
                raise DocumentNotParseable(f"Tika can't parse this file ({exc.code})") from None
            raise ParserUnavailable(f"Tika failed ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ParserUnavailable(f"Tika unreachable at {self.url}: {exc}") from None
        try:
            items = json.loads(body)
        except ValueError:
            raise ParserUnavailable("Tika returned an unexpected response") from None
        if not isinstance(items, list):
            raise ParserUnavailable("Tika returned an unexpected response")
        return items


_BLOCKS = {"p", "li", "td", "th", "pre", "blockquote", "dt", "dd", "caption"}
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_SKIP = {"head", "script", "style", "title"}


class _XhtmlBlocks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self.page: int | None = None
        self.skip = 0
        self.level: int | None = None
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif tag == "div" and "page" in (dict(attrs).get("class") or "").split():
            self.flush()
            self.page = (self.page or 0) + 1
        elif tag in _HEADINGS or tag in _BLOCKS:
            self.flush()
            self.level = _HEADINGS.get(tag)
        elif tag == "br":
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _HEADINGS or tag in _BLOCKS or tag in ("body", "div"):
            self.flush()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.text.append(data)

    def flush(self) -> None:
        text = " ".join("".join(self.text).split())
        if text:
            self.blocks.append(Block(text, self.level, self.page))
        self.text, self.level = [], None


def blocks_from_xhtml(xhtml: str) -> list[Block]:
    parser = _XhtmlBlocks()
    parser.feed(xhtml)
    parser.close()
    parser.flush()
    return parser.blocks


class FakeParser:
    """For tests: plain text, with lines starting '#' as headings. `fail` raises it once."""

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.fail = fail
        self.parsed = 0

    async def parse(
        self, data: bytes, *, media_type: str | None = None, filename: str | None = None
    ) -> Document:
        if self.fail is not None:
            error, self.fail = self.fail, None
            raise error
        self.parsed += 1
        blocks = []
        for line in data.decode(errors="replace").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 0 < hashes <= 6:
                blocks.append(Block(stripped[hashes:].strip(), heading_level=hashes))
            else:
                blocks.append(Block(stripped))
        return Document(blocks, media_type)
