"""web_search: SearXNG first (self-hosted, free), Tavily as an optional paid fallback."""

import logging
from decimal import Decimal
from typing import Protocol

import httpx

from zerolag.config import Settings
from zerolag.tools.registry import ToolContext, ToolDef, ToolResult, register

log = logging.getLogger(__name__)

UNAVAILABLE = "Web search isn't available right now."
TIMEOUT_S = 10
TAVILY_URL = "https://api.tavily.com/search"


class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, n: int, ctx: ToolContext) -> list[dict]: ...


def _client(ctx: ToolContext) -> httpx.AsyncClient:
    if ctx.http:
        return ctx.http(timeout=TIMEOUT_S)
    return httpx.AsyncClient(timeout=TIMEOUT_S)


def _settings(ctx: ToolContext) -> Settings:
    return ctx.settings or Settings()


def _clean(rows: list, n: int) -> list[dict]:
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("url"):
            continue
        out.append(
            {
                "title": str(r.get("title") or ""),
                "url": str(r["url"]),
                "snippet": str(r.get("content") or ""),
            }
        )
        if len(out) == n:
            break
    return out


class SearxngProvider:
    name = "searxng"

    async def search(self, query: str, n: int, ctx: ToolContext) -> list[dict]:
        base = _settings(ctx).searxng_url.rstrip("/")
        async with _client(ctx) as http:
            resp = await http.get(
                f"{base}/search", params={"q": query, "format": "json", "safesearch": "1"}
            )
        resp.raise_for_status()
        return _clean(resp.json().get("results", []), n)


class TavilyProvider:
    name = "tavily"

    async def search(self, query: str, n: int, ctx: ToolContext) -> list[dict]:
        key = _settings(ctx).tavily_api_key.get_secret_value()
        async with _client(ctx) as http:
            resp = await http.post(
                TAVILY_URL,
                headers={"Authorization": f"Bearer {key}"},
                json={"query": query, "max_results": n, "search_depth": "basic"},
            )
        resp.raise_for_status()
        return _clean(resp.json().get("results", []), n)


async def _try(provider: SearchProvider, query: str, n: int, ctx: ToolContext) -> list[dict]:
    try:
        return await provider.search(query, n, ctx)
    except Exception as e:  # noqa: BLE001 - any failure means "try the next provider"
        # Type only: exception text could carry a URL or header we don't want in logs.
        log.warning("search provider %s failed: %s", provider.name, type(e).__name__)
        return []


async def search_with_fallback(query: str, n: int, ctx: ToolContext) -> ToolResult:
    settings = _settings(ctx)
    providers: list[tuple[SearchProvider, Decimal]] = [(SearxngProvider(), Decimal(0))]
    if settings.tavily_api_key.get_secret_value():
        providers.append((TavilyProvider(), settings.tavily_cost_usd))
    for provider, cost in providers:
        results = await _try(provider, query, n, ctx)
        if results:
            return ToolResult(
                ok=True,
                result={"results": results, "provider": provider.name},
                provider=provider.name,
                cost_usd=cost,
            )
    return ToolResult(ok=False, error=UNAVAILABLE)


async def _web_search(data: dict, ctx: ToolContext) -> ToolResult:
    return await search_with_fallback(data["query"], data.get("num_results", 5), ctx)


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
