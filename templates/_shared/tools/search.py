"""Vendored from Zerolag's services/zerolag/zerolag/tools/search.py: keep identical (templates/test_vendored_tools.py checks).

web_search: SearXNG first (self-hosted, free), Tavily as an optional paid fallback."""

import asyncio
import json
import logging
import re
import time
from decimal import Decimal
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from .config import Settings
from .registry import ToolContext, ToolDef, ToolResult, register

log = logging.getLogger(__name__)

UNAVAILABLE = "Web search isn't available right now."
TOTAL_S = 15  # one deadline for both providers, under the gateway's 20 s per call
SEARXNG_S = 8  # SearXNG's share; Tavily gets whatever is left
MAX_BODY = 1_000_000
TAVILY_URL = "https://api.tavily.com/search"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
# Lone surrogates, line/paragraph separators and bidi controls: unsafe to pass on as text.
_UNSAFE = re.compile("[\ud800-\udfff\u2028\u2029\u200e\u200f\u202a-\u202e\u2066-\u2069]")


class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, n: int, ctx: ToolContext, timeout: float) -> list[dict]: ...


def _client(ctx: ToolContext, timeout: float) -> httpx.AsyncClient:
    if ctx.http:
        return ctx.http(timeout=timeout)
    return httpx.AsyncClient(timeout=timeout)


def _settings(ctx: ToolContext) -> Settings:
    return ctx.settings or Settings()


def _text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return _CONTROL.sub(" ", _UNSAFE.sub("", value)).strip()[:limit]


def _clean(rows: object, n: int) -> list[dict]:
    """Keep only well-formed rows: string fields, http(s) URLs, bounded lengths."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        url = r.get("url")
        if not isinstance(url, str) or len(url) > 2000 or _CONTROL.search(url) or " " in url:
            continue
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        out.append(
            {
                "title": _text(r.get("title"), 300) or "",
                "url": url,
                "snippet": _text(r.get("content"), 1000) or "",
            }
        )
        if len(out) == n:
            break
    return out


async def _json(http: httpx.AsyncClient, method: str, url: str, **kw) -> dict:
    """Send a request and read at most MAX_BODY bytes of the reply; over the cap is an error."""
    async with http.stream(method, url, **kw) as resp:
        resp.raise_for_status()
        body = b""
        async for chunk in resp.aiter_bytes():
            body += chunk
            if len(body) > MAX_BODY:
                raise ValueError("response too large")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise TypeError("unexpected response")
    return data


class SearxngProvider:
    name = "searxng"

    async def search(self, query: str, n: int, ctx: ToolContext, timeout: float) -> list[dict]:
        base = _settings(ctx).searxng_url.rstrip("/")
        async with _client(ctx, timeout) as http:
            data = await _json(
                http,
                "GET",
                f"{base}/search",
                params={"q": query, "format": "json", "safesearch": "1"},
            )
        return _clean(data.get("results"), n)


class TavilyProvider:
    name = "tavily"

    async def search(self, query: str, n: int, ctx: ToolContext, timeout: float) -> list[dict]:
        key = _settings(ctx).tavily_api_key.get_secret_value().strip()
        async with _client(ctx, timeout) as http:
            data = await _json(
                http,
                "POST",
                TAVILY_URL,
                headers={"Authorization": f"Bearer {key}"},
                json={"query": query, "max_results": n, "search_depth": "basic"},
            )
        return _clean(data.get("results"), n)


async def _try(
    provider: SearchProvider, query: str, n: int, ctx: ToolContext, timeout: float
) -> list[dict] | None:
    """The provider's rows (possibly none), or None when it failed or timed out."""
    try:
        return await asyncio.wait_for(provider.search(query, n, ctx, timeout), timeout)
    except Exception as e:  # noqa: BLE001 - any failure means "try the next provider"
        # Type only: exception text could carry a URL or header we don't want in logs.
        log.warning("search provider %s failed: %s", provider.name, type(e).__name__)
        return None


async def search_with_fallback(query: str, n: int, ctx: ToolContext) -> ToolResult:
    settings = _settings(ctx)
    start = time.monotonic()
    providers: list[tuple[SearchProvider, Decimal, float]] = [
        (SearxngProvider(), Decimal(0), SEARXNG_S)
    ]
    if settings.tavily_api_key.get_secret_value().strip():
        providers.append((TavilyProvider(), settings.tavily_cost_usd, TOTAL_S))
    answered: tuple[str, Decimal] | None = None  # the last provider that replied, even empty
    for provider, cost, cap in providers:
        # Tavily gets what's left of the shared deadline.
        timeout = min(cap, TOTAL_S - (time.monotonic() - start))
        if timeout <= 0:
            break
        results = await _try(provider, query, n, ctx, timeout)
        if results is None:
            continue
        answered = (provider.name, cost)  # the last to reply, so a paid empty answer is costed
        if results:
            return ToolResult(
                ok=True,
                result={"results": results, "provider": provider.name},
                provider=provider.name,
                cost_usd=cost,
            )
    if answered:
        # A provider replied but found nothing: that's an answer, not an outage.
        # (A Tavily reply with 0 results is recorded at cost 0, though Tavily may bill it.)
        name, cost = answered
        return ToolResult(
            ok=True, result={"results": [], "provider": name}, provider=name, cost_usd=cost
        )
    return ToolResult(ok=False, error=UNAVAILABLE)


async def _web_search(data: dict, ctx: ToolContext) -> ToolResult:
    return await search_with_fallback(data["query"], int(data.get("num_results", 5)), ctx)


register(
    ToolDef(
        "web_search",
        "Search the web. Returns titles, URLs and snippets.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 400},
                "num_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        _web_search,
    )
)
