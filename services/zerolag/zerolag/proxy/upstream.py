from collections.abc import Mapping

import httpx

from zerolag.config import Settings

_DEFAULT_VERSION = "2023-06-01"
_TIMEOUT = 600.0


def _headers(settings: Settings, incoming: Mapping[str, str]) -> dict[str, str]:
    headers = {
        "x-api-key": settings.anthropic_api_key.get_secret_value(),
        "content-type": "application/json",
        "anthropic-version": incoming.get("anthropic-version") or _DEFAULT_VERSION,
    }
    if beta := incoming.get("anthropic-beta"):
        headers["anthropic-beta"] = beta
    return headers


async def forward(
    client: httpx.AsyncClient,
    settings: Settings,
    body: bytes,
    incoming_headers: Mapping[str, str],
) -> httpx.Response:
    """Non-streaming POST to Anthropic /v1/messages. Never forwards the caller's auth headers."""
    return await client.post(
        f"{settings.anthropic_base_url.rstrip('/')}/v1/messages",
        content=body,
        headers=_headers(settings, incoming_headers),
        timeout=_TIMEOUT,
    )


async def open_stream(
    client: httpx.AsyncClient,
    settings: Settings,
    body: bytes,
    incoming_headers: Mapping[str, str],
) -> httpx.Response:
    """Start a streaming POST; the caller must close the returned response."""
    request = client.build_request(
        "POST",
        f"{settings.anthropic_base_url.rstrip('/')}/v1/messages",
        content=body,
        headers=_headers(settings, incoming_headers),
        timeout=_TIMEOUT,
    )
    return await client.send(request, stream=True)
