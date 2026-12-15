"""Webhooks to an outside task's caller.

`check_url` holds the rules a `webhook_url` must meet when a task is created, the same as the
`task` template's (`templates/task/skeleton/app/webhooks.py`): a public `https` address on
port 443, with no user name or password. A literal IP must be public; a host name is only
checked by its form here (the delivery resolves it and checks every address it gets).
"""

import httpx

from zerolag.tools import public_fetch

BAD_WEBHOOK_URL = "The webhook URL must be a public https address."
MAX_URL = 2000


class BadWebhookUrl(ValueError):
    def __init__(self) -> None:
        super().__init__(BAD_WEBHOOK_URL)


def check_url(url: str) -> str:
    """Return `url` when it may be a webhook destination, else raise BadWebhookUrl. No DNS
    lookup happens here."""
    if not isinstance(url, str) or len(url) > MAX_URL or not url.lower().startswith("https://"):
        raise BadWebhookUrl
    try:
        if httpx.URL(url).userinfo:
            raise BadWebhookUrl
        parsed, host, literal = public_fetch._check_url(url)
    except (public_fetch.NotPublic, public_fetch.FetchFailed, httpx.InvalidURL, ValueError):
        raise BadWebhookUrl from None
    if parsed.scheme != "https" or parsed.port not in (None, 443) or not host:
        raise BadWebhookUrl
    if literal is not None and not public_fetch.is_public_ip(literal):
        raise BadWebhookUrl
    return url
