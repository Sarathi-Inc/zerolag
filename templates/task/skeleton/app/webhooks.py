"""Webhooks to the task's caller (spec §6.9). For now: the destination check made when a
task is created. Only public `https` addresses on port 443, resolved with the same
public-address guard as `read_page` (`zltools/public_fetch.py`)."""

from collections.abc import Awaitable, Callable, Iterable

from . import messages
from .zltools import public_fetch

Resolver = Callable[[str], Awaitable[Iterable[str]] | Iterable[str]]
MAX_URL = 2000


class BadWebhookUrl(ValueError):
    def __init__(self) -> None:
        super().__init__(messages.BAD_WEBHOOK_URL)


async def check_destination(url: object, resolver: Resolver | None = None) -> str:
    """Return `url` when it is a public https address, else raise BadWebhookUrl. Every
    address the host resolves to must be public (`resolver` defaults to the OS's)."""
    if not isinstance(url, str) or len(url) > MAX_URL or not url.lower().startswith("https://"):
        raise BadWebhookUrl
    try:
        parsed, host, literal = public_fetch._check_url(url)
        if parsed.scheme != "https" or parsed.port not in (None, 443):
            raise BadWebhookUrl
        if literal is None:
            await public_fetch._resolve(resolver or public_fetch.system_resolver, host)
    except (public_fetch.NotPublic, public_fetch.FetchFailed):
        raise BadWebhookUrl from None
    return url
