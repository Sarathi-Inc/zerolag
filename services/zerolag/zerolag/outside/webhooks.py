"""Webhooks to an outside task's caller.

`check_url` holds the rules a `webhook_url` must meet when a task is created, the same as the
`task` template's (`templates/task/skeleton/app/webhooks.py`): a public `https` address on
port 443, with no user name or password. A literal IP must be public; a host name is only
checked by its form here (the delivery resolves it and checks every address it gets).

Deliveries (`WebhookDelivery` rows, queued by `outside.tasks` once on a task's first wait and
once at its end) are sent only by the minute tick `outside.webhooks` (`deliver_due`). They are
signed as Standard Webhooks, byte for byte the template's `sign`: headers `webhook-id` (the
delivery's id, the same on every retry), `webhook-timestamp` and `webhook-signature`. The host
is resolved with `read_page`'s guard (`zerolag.tools.public_fetch`) at each attempt; the
connection goes to the address just checked (Host and SNI the host name) and follows no
redirect. A 2xx delivers it; anything else retries after BACKOFF_S, giving up after ATTEMPTS.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select

from zerolag.assistant import runtime as jobs
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.models import Employee
from zerolag.outside import tasks as ot
from zerolag.outside.models import EmployeeKey, EmployeeTask, WebhookDelivery
from zerolag.tools import public_fetch

log = logging.getLogger(__name__)

BAD_WEBHOOK_URL = "The webhook URL must be a public https address."
MAX_URL = 2000
TICK = "outside.webhooks"
BACKOFF_S = (30, 120, 600, 3600, 21600, 86400)  # after attempt 1, 2, ... (7 attempts in all)
ATTEMPTS = len(BACKOFF_S) + 1
TIMEOUT_S = 10.0
PREFIX = "whsec_"
BATCH = 50
SENDING = 10  # concurrent sends per tick
# A claimed delivery is not due again for this long, so a second tick never sends it while
# the first is still sending (a send takes at most TIMEOUT_S); a crash mid-send retries after.
CLAIM_S = 300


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


# ---- signing (byte for byte the task template's)


def _key(secret: str) -> bytes:
    raw = secret.removeprefix(PREFIX).strip()
    return base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)


def sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    """The `webhook-signature` value for a message: `v1,<base64>`."""
    signed = f"{msg_id}.{timestamp}.".encode() + body
    mac = hmac.new(_key(secret), signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


# ---- sending


async def post(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    resolver: public_fetch.Resolver,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
    timeout_s: float = TIMEOUT_S,
) -> int | None:
    """POST `body` to a public https `url`, as the template's `post`: the destination is
    checked and resolved now, the connection goes to the address checked, and a redirect is
    not followed. Returns the reply's status, or None when it was refused or never answered."""
    try:
        parsed, host, ips = await _public_addresses(url, resolver)
    except BadWebhookUrl:
        return None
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
                        return response.status_code
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if i == len(ips) - 1:
                        raise
    except (TimeoutError, httpx.HTTPError, ValueError):
        pass  # it never answered; tried again later
    return None


async def _public_addresses(
    url: str, resolver: public_fetch.Resolver
) -> tuple[httpx.URL, str, list[str]]:
    """`(url, host, addresses)` when `url` passes `check_url` and its host resolves to public
    addresses only, else BadWebhookUrl."""
    check_url(url)
    try:
        parsed, host, literal = public_fetch._check_url(url)
        ips = [literal] if literal else await public_fetch._resolve(resolver, host)
    except (public_fetch.NotPublic, public_fetch.FetchFailed):
        raise BadWebhookUrl from None
    return parsed, host, ips


def _body(app: Any, event: str, view: dict, slug: str | None) -> bytes:
    base = app.state.settings.public_base_url.rstrip("/")
    data = {
        "type": f"task.{event}",
        "task": view,
        "result_url": f"{base}/employees/{slug}/v1/tasks/{view['id']}",
    }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


async def _claim(app: Any, now: datetime) -> list[str]:
    """The ids of up to BATCH due deliveries, claimed (made not due for CLAIM_S) and
    committed before anything is sent."""
    async with app.state.sessionmaker() as db:
        rows = (
            await db.scalars(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.delivered_at.is_(None),
                    WebhookDelivery.gave_up_at.is_(None),
                    WebhookDelivery.next_attempt_at <= now,
                )
                .order_by(WebhookDelivery.next_attempt_at)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for row in rows:
            row.next_attempt_at = now + timedelta(seconds=CLAIM_S)
        ids = [row.id for row in rows]
        await db.commit()
    return ids


Outcome = Literal["delivered", "failed", "gave_up"]


def _secret_of(employee: Employee, settings: Any) -> str | None:
    """The employee's webhook secret, or None when it is missing or can't be unsealed or
    decoded (a delivery then gives up at once: no retry would fix it)."""
    if not employee.webhook_secret:
        return None
    try:
        secret = jobs.unseal(employee.webhook_secret, settings)
        _key(secret)
    except (ConnectionsError, ValueError, TypeError, AttributeError):
        return None
    return secret if isinstance(secret, str) else None


async def _send_one(
    app: Any,
    delivery_id: str,
    resolver: public_fetch.Resolver,
    client_factory: Callable[[], httpx.AsyncClient] | None,
) -> Outcome | None:
    """Send one delivery; None when it is gone."""
    async with app.state.sessionmaker() as db:
        found = (
            await db.execute(
                select(WebhookDelivery, EmployeeTask, Employee, EmployeeKey.revoked_at)
                .join(EmployeeTask, EmployeeTask.id == WebhookDelivery.task_id)
                .join(Employee, Employee.id == EmployeeTask.employee_id)
                .join(EmployeeKey, EmployeeKey.id == EmployeeTask.key_id)
                .where(WebhookDelivery.id == delivery_id)
            )
        ).one_or_none()
    if found is None:
        return None
    delivery, task, employee, revoked_at = found
    live = employee.outside_enabled and revoked_at is None
    secret = _secret_of(employee, app.state.settings) if live else None
    if not secret or not task.webhook_url:
        log.warning(
            "webhook %s not sent: outside access is off, its key is revoked, or no secret",
            delivery.id,
        )
        return "gave_up"
    body = _body(app, delivery.event, await ot.view(app, task), employee.slug)
    stamp = int(time.time())
    headers = {
        "webhook-id": delivery.id,
        "webhook-timestamp": str(stamp),
        "webhook-signature": sign(secret, delivery.id, stamp, body),
    }
    status = await post(
        task.webhook_url, body, headers, resolver=resolver, client_factory=client_factory
    )
    return "delivered" if status is not None and 200 <= status < 300 else "failed"


async def _record(app: Any, delivery_id: str, now: datetime, outcome: Outcome) -> None:
    async with app.state.sessionmaker() as db:
        row = await db.get(WebhookDelivery, delivery_id, with_for_update=True)
        if row is None:
            return
        if outcome == "gave_up":
            row.gave_up_at = now
        elif outcome == "delivered":
            row.attempts += 1
            row.delivered_at = now
        else:
            row.attempts += 1
            if row.attempts >= ATTEMPTS:
                row.gave_up_at = now
            else:
                row.next_attempt_at = now + timedelta(seconds=BACKOFF_S[row.attempts - 1])
        await db.commit()


async def deliver_due(
    app: Any,
    now: datetime,
    resolver: public_fetch.Resolver = public_fetch.system_resolver,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> None:
    """The minute tick: send every due delivery (claimed first, so two ticks never send one
    twice at once), at most SENDING at a time. A send that raises counts as a failed attempt,
    so every delivery ends delivered or given up."""
    ids = await _claim(app, now)
    gate = asyncio.Semaphore(SENDING)

    async def one(delivery_id: str) -> None:
        async with gate:
            try:
                outcome = await _send_one(app, delivery_id, resolver, client_factory)
            except Exception as exc:  # noqa: BLE001 - id and type only, never the text
                log.warning("webhook %s failed: %s", delivery_id, type(exc).__name__)
                outcome = "failed"
            if outcome is None:
                return
            try:
                await _record(app, delivery_id, now, outcome)
            except Exception as exc:  # noqa: BLE001 - id and type only, never the text
                log.warning("webhook %s not recorded: %s", delivery_id, type(exc).__name__)

    await asyncio.gather(*(one(i) for i in ids))


jobs.register_tick(TICK, ot.EVERY_MINUTE, deliver_due)
