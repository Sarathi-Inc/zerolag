"""read_page and fetch_json: public web reads through `public_get`."""

import asyncio
import json
import re
import warnings
from html import unescape

import httpx

from zerolag.tools.public_fetch import (
    BAD_ENCODING,
    FetchFailed,
    NotPublic,
    UnsupportedType,
    public_get,
    system_resolver,
)
from zerolag.tools.registry import ToolContext, ToolDef, ToolResult, register

# trafilatura (imported lazily) pulls in urllib3's optional SOCKS module, which warns
# when PySocks is absent; we never use it.
warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

PAGE_FETCH_BYTES = 5 * 1024 * 1024
PAGE_TEXT_BYTES = 100 * 1024
EXTRACT_HTML_BYTES = 1024 * 1024  # lxml/trafilatura cost grows fast with input size
# Extraction is CPU- and memory-heavy and runs in threads that can't be cancelled, so at
# most two run at once; other calls wait their turn inside the tool deadline.
_EXTRACTIONS = asyncio.Semaphore(2)
JSON_BYTES = 256 * 1024
MAX_REDIRECTS = 3
FETCH_TIMEOUT_S = 18.0  # inside the gateway's 20 s per-call limit

PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
JSON_TYPES = ("application/json", "+json")


async def _get(
    url: str, ctx: ToolContext, *, max_bytes: int, accept: tuple[str, ...], read_error_body=True
):
    return await public_get(
        url,
        resolver=ctx.resolver or system_resolver,
        client_factory=ctx.public_http,
        max_bytes=max_bytes,
        timeout_s=FETCH_TIMEOUT_S,
        max_redirects=MAX_REDIRECTS,
        accept=accept,
        read_error_body=read_error_body,
    )


_SKIP_BLOCKS = ("script", "style", "noscript", "template", "svg", "head", "title")
_BLOCK_START = re.compile(r"<(" + "|".join(_SKIP_BLOCKS) + r")(?=[\s/>])")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _strip_tags(html: str) -> tuple[str, str]:
    """Linear tag stripper for the fallback path. Unlike HTMLParser it never builds
    attribute lists (a tag with a million attributes is just skipped to its `>`)."""
    html = html[:EXTRACT_HTML_BYTES]
    lower = html.translate(_ASCII_LOWER)  # same length, so indexes line up
    title = ""
    t = lower.find("<title")
    if t != -1:
        start = lower.find(">", t)
        end = lower.find("</title", start) if start != -1 else -1
        if end != -1:
            title = " ".join(unescape(html[start + 1 : end]).split())
    parts: list[str] = []
    pos, n = 0, len(html)
    while pos < n:
        lt = lower.find("<", pos)
        if lt == -1:
            parts.append(html[pos:])
            break
        parts.append(html[pos:lt])
        if lower.startswith("<!--", lt):
            close = lower.find("-->", lt + 4)
            pos = n if close == -1 else close + 3
            continue
        block = _BLOCK_START.match(lower, lt)
        if block:
            close = lower.find("</" + block.group(1), lt)
            close = lower.find(">", close) if close != -1 else -1
            pos = n if close == -1 else close + 1
            continue
        gt = lower.find(">", lt)
        pos = n if gt == -1 else gt + 1
        parts.append(" ")
    text = " ".join(unescape("".join(parts)).split())
    return title, text


def _trafilatura_extract(html: str, url: str) -> tuple[str, str] | None:
    import trafilatura

    doc = trafilatura.bare_extraction(html, url=url, with_metadata=True, include_comments=False)
    if doc is None or not (doc.text or "").strip():
        return None
    return (doc.title or "").strip(), doc.text.strip()


def _decode(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):  # unknown charset, or a codec like idna that can't
        return body.decode("utf-8", errors="replace")


def _cap(text: str, limit: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    return raw[:limit].decode("utf-8", errors="ignore"), True


# Compression magic at the start of a "text" body. trafilatura sniffs and inflates
# compressed *bytes* input itself (up to 20 MB, then lxml parses it), so the extractor
# only ever gets decoded text — and bodies that are still compressed are refused.
_COMPRESSED_MAGIC = (
    b"\x1f\x8b",
    b"\x28\xb5\x2f\xfd",
    b"\x78\x01",
    b"\x78\x5e",
    b"\x78\x9c",
    b"\x78\xda",
)


class _StillCompressed(Exception):
    pass


def _extract_page(body: bytes, content_type: str, charset: str | None, url: str):
    """Return (title, text, cut) from a page body. Always hands the extractor a str."""
    if body.startswith(_COMPRESSED_MAGIC):
        raise _StillCompressed
    if content_type == "text/plain":
        return "", _decode(body, charset), False
    cut = len(body) > EXTRACT_HTML_BYTES
    html = _decode(body[:EXTRACT_HTML_BYTES], charset)
    try:
        extracted = _trafilatura_extract(html, url)
    except Exception:  # noqa: BLE001 — any extractor failure falls back to the tag strip
        extracted = None
    if extracted:
        return (*extracted, cut)
    return (*_strip_tags(html), cut)


def _fail(e: Exception) -> ToolResult:
    return ToolResult(ok=False, error=str(e))


async def read_page(data: dict, ctx: ToolContext) -> ToolResult:
    url = data["url"]
    try:
        page = await _get(
            url, ctx, max_bytes=PAGE_FETCH_BYTES, accept=PAGE_TYPES, read_error_body=False
        )
    except UnsupportedType:
        return ToolResult(ok=False, error="That address isn't a web page or plain text.")
    except (NotPublic, FetchFailed) as e:
        return _fail(e)
    if page.status >= 400:
        return ToolResult(ok=False, error=f"The page answered with HTTP {page.status}.")
    try:
        async with _EXTRACTIONS:
            title, text, html_cut = await asyncio.to_thread(
                _extract_page, page.body, page.content_type, page.charset, page.final_url
            )
    except _StillCompressed:
        return ToolResult(ok=False, error=BAD_ENCODING)
    text, cut = _cap(text, PAGE_TEXT_BYTES)
    return ToolResult(
        ok=True,
        result={
            "url": url,
            "final_url": page.final_url,
            "title": title,
            "text": text,
            "truncated": page.truncated or html_cut or cut,
        },
    )


async def fetch_json(data: dict, ctx: ToolContext) -> ToolResult:
    url = data["url"]
    query = data.get("query")
    if query:
        try:
            url = str(httpx.URL(url).copy_merge_params(query))
        except (httpx.InvalidURL, UnicodeError, TypeError, ValueError):
            return ToolResult(ok=False, error="That isn't a valid web address.")
    try:
        reply = await _get(url, ctx, max_bytes=JSON_BYTES, accept=JSON_TYPES)
    except UnsupportedType:
        return ToolResult(ok=False, error="That address didn't return JSON.")
    except (NotPublic, FetchFailed) as e:
        return _fail(e)
    if reply.truncated:
        return ToolResult(ok=False, error="The reply was larger than 256 KB.")
    try:
        parsed = json.loads(reply.body)
    except (ValueError, RecursionError):
        return ToolResult(ok=False, error="The reply wasn't valid JSON.")
    return ToolResult(ok=True, result={"status": reply.status, "json": parsed})


_URL = {"type": "string", "minLength": 1, "maxLength": 2000}

register(
    ToolDef(
        "read_page",
        "Fetch a public web page and return its readable text.",
        {
            "type": "object",
            "properties": {"url": _URL},
            "required": ["url"],
            "additionalProperties": False,
        },
        read_page,
    )
)
register(
    ToolDef(
        "fetch_json",
        "GET a public JSON API and return the parsed response.",
        {
            "type": "object",
            "properties": {
                "url": _URL,
                "query": {
                    "type": "object",
                    "additionalProperties": {"type": ["string", "integer", "number", "boolean"]},
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        fetch_json,
    )
)
