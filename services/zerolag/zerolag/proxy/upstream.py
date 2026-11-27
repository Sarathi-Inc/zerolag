import json
from collections.abc import Mapping

import httpx

from zerolag.models_catalog.routing import Route

_DEFAULT_VERSION = "2023-06-01"
_TIMEOUT = 600.0


def _url(route: Route, path: str) -> str:
    return f"{route.provider.effective_base_url.rstrip('/')}{path}"


def _anthropic_headers(route: Route, incoming: Mapping[str, str]) -> dict[str, str]:
    headers = {
        "x-api-key": route.key,
        "content-type": "application/json",
        "anthropic-version": incoming.get("anthropic-version") or _DEFAULT_VERSION,
    }
    if beta := incoming.get("anthropic-beta"):
        headers["anthropic-beta"] = beta
    return headers


async def forward(
    client: httpx.AsyncClient,
    route: Route,
    body: bytes,
    incoming_headers: Mapping[str, str],
) -> httpx.Response:
    """Non-streaming POST to Anthropic /v1/messages. Never forwards the caller's auth headers."""
    return await client.post(
        _url(route, "/v1/messages"),
        content=body,
        headers=_anthropic_headers(route, incoming_headers),
        timeout=_TIMEOUT,
    )


async def open_stream(
    client: httpx.AsyncClient,
    route: Route,
    body: bytes,
    incoming_headers: Mapping[str, str],
) -> httpx.Response:
    """Start a streaming POST; the caller must close the returned response."""
    request = client.build_request(
        "POST",
        _url(route, "/v1/messages"),
        content=body,
        headers=_anthropic_headers(route, incoming_headers),
        timeout=_TIMEOUT,
    )
    return await client.send(request, stream=True)


def _openai_request(client: httpx.AsyncClient, route: Route, payload: dict) -> httpx.Request:
    # No caller header is forwarded: only zerolag's key for this provider.
    return client.build_request(
        "POST",
        _url(route, "/chat/completions"),
        content=json.dumps(payload).encode(),
        headers={"authorization": f"Bearer {route.key}", "content-type": "application/json"},
        timeout=_TIMEOUT,
    )


async def forward_openai(client: httpx.AsyncClient, route: Route, payload: dict) -> httpx.Response:
    """Non-streaming POST to an OpenAI-compatible /chat/completions."""
    return await client.send(_openai_request(client, route, payload))


async def open_stream_openai(
    client: httpx.AsyncClient, route: Route, payload: dict
) -> httpx.Response:
    """Start a streaming /chat/completions POST; the caller must close the returned response."""
    return await client.send(_openai_request(client, route, payload), stream=True)
