"""Webhooks to a task's caller, inside Zerolag: a port of the task template's `webhooks.py`
(spec §6.9), signed as Standard Webhooks: headers `webhook-id`, `webhook-timestamp` and
`webhook-signature` (`v1,` plus the base64 of HMAC-SHA256 over `{id}.{timestamp}.{body}`,
keyed with the decoded part of `whsec_...`).

Destinations are public `https` addresses on port 443, resolved with the same guard as
`read_page` (`zerolag.tools.public_fetch`, the source of the template's vendored copy, whose
private helpers this module reuses so there is one definition of "public"). A delivery
connects to the address it just checked (pinned, with the host name as SNI and `Host`), never
to a second lookup, and follows no redirect.

The secret is the agent's (`TaskCtx.webhook_secret`, unsealed per attempt): it is passed in,
never stored, logged or put in an error here."""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

import httpx

from zerolag.agents.task import messages
from zerolag.agents.task.durable import WEBHOOK_BACKOFF_S
from zerolag.agents.task.store import Task
from zerolag.tools import public_fetch

Resolver = Callable[[str], Awaitable[Iterable[str]] | Iterable[str]]
MAX_URL = 2000
BACKOFF_S = WEBHOOK_BACKOFF_S  # after attempt 1, 2, ... (7 attempts in all)
ATTEMPTS = len(BACKOFF_S) + 1
TIMEOUT_S = 10.0
TOLERANCE_S = 300
PREFIX = "whsec_"


class BadWebhookUrl(ValueError):
    def __init__(self) -> None:
        super().__init__(messages.BAD_WEBHOOK_URL)


# ---- signing


def _key(secret: str) -> bytes:
    raw = secret.removeprefix(PREFIX).strip()
    return base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)


def sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    """The `webhook-signature` value for a message: `v1,<base64>`."""
    signed = f"{msg_id}.{timestamp}.".encode() + body
    mac = hmac.new(_key(secret), signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify(
    secret: str | Sequence[str],
    headers: Mapping[str, str],
    body: bytes,
    *,
    tolerance_s: int = TOLERANCE_S,
    now: float | None = None,
) -> bool:
    """True when the message is signed by `secret` (or any of a list: a rotation) and its
    timestamp is within `tolerance_s` seconds of `now`. The header may carry several
    space-separated signatures."""
    lower = {k.lower(): v for k, v in headers.items()}
    msg_id, stamp, header = (
        lower.get(k) for k in ("webhook-id", "webhook-timestamp", "webhook-signature")
    )
    if not (msg_id and stamp and header):
        return False
    try:
        timestamp = int(stamp)
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - timestamp) > tolerance_s:
        return False
    secrets = [secret] if isinstance(secret, str) else list(secret)
    given = [part for part in header.split() if part.startswith("v1,")]
    for candidate in secrets:
        try:
            expected = sign(candidate, msg_id, timestamp, body)
        except (ValueError, binascii.Error):
            continue
        if any(hmac.compare_digest(expected, g) for g in given):
            return True
    return False


# ---- the destination


async def _public_addresses(
    url: object, resolver: Resolver | None
) -> tuple[httpx.URL, str, list[str]]:
    """`(url, host, addresses)` for a public https URL on port 443 whose host resolves to
    public addresses only, else BadWebhookUrl."""
    if not isinstance(url, str) or len(url) > MAX_URL or not url.lower().startswith("https://"):
        raise BadWebhookUrl
    try:
        parsed, host, literal = public_fetch._check_url(url)
        if parsed.scheme != "https" or parsed.port not in (None, 443):
            raise BadWebhookUrl
        ips = (
            [literal]
            if literal
            else await public_fetch._resolve(resolver or public_fetch.system_resolver, host)
        )
    except (public_fetch.NotPublic, public_fetch.FetchFailed):
        raise BadWebhookUrl from None
    return parsed, host, ips


async def check_destination(url: object, resolver: Resolver | None = None) -> str:
    """Return `url` when it is a public https address, else raise BadWebhookUrl. Every
    address the host resolves to must be public (`resolver` defaults to the OS's)."""
    await _public_addresses(url, resolver)
    return url  # type: ignore[return-value]


# ---- sending


@dataclass(frozen=True)
class Sent:
    status_code: int | None  # None: refused or never answered
    sent: bool  # a request left (False: the destination check refused it)


def body_of(task: Task, public_url: str | None) -> bytes:
    """The message body. `result_url` is relative when the agent has no public URL."""
    path = f"/v1/tasks/{task.id}"
    data = {
        "type": f"task.{task.status}",
        "task": {
            "id": task.id,
            "status": task.status,
            "usage": {
                "tokens_in": task.tokens_in,
                "tokens_out": task.tokens_out,
                "cost_usd": task.cost_usd,
                "tool_calls": task.tool_calls,
                "running_s": task.running_s,
            },
            "error": task.error,
        },
        "result_url": (public_url.rstrip("/") + path) if public_url else path,
    }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


async def post(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    resolver: Resolver | None = None,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
    timeout_s: float = TIMEOUT_S,
) -> Sent:
    """POST `body` to a public https `url`: the destination is checked and resolved now,
    the connection goes to the address checked, and a redirect is not followed. The reply's
    body is ignored."""
    try:
        parsed, host, ips = await _public_addresses(url, resolver)
    except BadWebhookUrl:
        return Sent(None, False)
    factory = client_factory or public_fetch.default_client_factory
    try:
        async with asyncio.timeout(timeout_s):
            for i, ip in enumerate(ips):
                client = factory()
                try:
                    public_fetch._check_client(client)
                except RuntimeError:
                    await client.aclose()
                    raise
                request = client.build_request(
                    "POST",
                    parsed.copy_with(host=ip),
                    content=body,
                    headers={
                        **headers,
                        "Host": f"[{host}]" if ":" in host else host,
                        "Content-Type": "application/json",
                        "User-Agent": "Zerolag-Webhooks/1.0",
                    },
                    extensions={"sni_hostname": host},
                )
                try:
                    async with client:
                        response = await client.send(request, stream=True, follow_redirects=False)
                        await response.aclose()
                        return Sent(response.status_code, True)
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if i == len(ips) - 1:
                        raise
    except (TimeoutError, httpx.HTTPError, ValueError):
        pass  # it never answered; the caller records no status and tries again later
    return Sent(None, True)
