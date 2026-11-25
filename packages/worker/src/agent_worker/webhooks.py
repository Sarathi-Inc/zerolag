"""Webhooks: signed events to checked destinations (ADR 0012 §7, #142, acceptance #27).

**Where a webhook may go.** A destination is checked when it's registered and again at
every delivery, after DNS resolution:

* `https` only (plain `http` only where the operator allows it, for local receivers);
* no credentials in the URL;
* every address the name resolves to must be public. Loopback, private, link-local,
  carrier-grade NAT, multicast, reserved, unspecified and IPv4-mapped forms of them are
  refused, and so is the whole name if any one address is. Cloud metadata addresses
  are refused always, even inside networks an operator allows;
* the connection then goes to the address that was checked, not to a fresh lookup (no
  DNS rebinding), with TLS still verified against the name;
* redirects are never followed: a 3xx is a failed attempt.

**What's sent.** A JSON event, signed with HMAC-SHA256 over `<timestamp>.<body>` with the
webhook's own secret:

    Agent-Builder-Event: run.finished
    Agent-Builder-Event-Id: <stable per event>
    Agent-Builder-Delivery-Attempt: 1
    Agent-Builder-Signature: t=<unix seconds>,v1=<hex>

A receiver checks the signature, rejects old timestamps, and de-duplicates by event ID.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

EVENTS = ("run.finished", "run.waiting_for_approval", "run.needs_reconciliation", "agent.emit")
EMIT_EVENT = "agent.emit"  # what an agent's emit step sends (#200)
METADATA = (
    ipaddress.ip_network("169.254.169.254/32"),  # AWS, GCP, Azure, OpenStack, ...
    ipaddress.ip_network("169.254.170.2/32"),  # ECS task metadata
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS over IPv6
)


class DestinationRefused(Exception):
    """A destination that may not receive webhooks. The message is safe to show."""


@dataclass(frozen=True)
class Destination:
    url: str
    scheme: str
    host: str
    port: int
    path: str  # with the query
    addresses: tuple[str, ...]  # the checked addresses, in the resolver's order


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(text.split("%", 1)[0])  # drop an IPv6 zone
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


class DestinationPolicy:
    def __init__(
        self,
        *,
        allow_http: bool = False,
        allowed_networks: Iterable[str] = (),
        resolver: Any = None,
    ) -> None:
        """`allowed_networks`: internal networks an operator lets webhooks reach (an
        on-premises receiver). Empty by default; metadata addresses are refused anyway."""
        self.allow_http = allow_http
        self.allowed = tuple(ipaddress.ip_network(n, strict=False) for n in allowed_networks)
        self.resolver = resolver or _resolve

    def address_allowed(self, text: str) -> bool:
        address = _ip(text)
        if any(address in net for net in METADATA):
            return False
        if any(address in net for net in self.allowed):
            return True
        return address.is_global and not address.is_multicast

    async def check(self, url: str) -> Destination:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme != "https" and not (scheme == "http" and self.allow_http):
            raise DestinationRefused("a webhook URL must use https")
        if parts.username or parts.password:
            raise DestinationRefused("a webhook URL can't carry credentials")
        host = (parts.hostname or "").rstrip(".").lower()
        if not host:
            raise DestinationRefused("a webhook URL needs a host")
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            raise DestinationRefused("not a valid port") from None
        try:
            addresses = await self.resolver(host, port)
        except OSError:
            raise DestinationRefused(f"{host} doesn't resolve") from None
        if not addresses:
            raise DestinationRefused(f"{host} doesn't resolve")
        refused = [a for a in addresses if not self.address_allowed(a)]
        if refused:
            raise DestinationRefused(
                f"{host} resolves to an address webhooks may not reach ({refused[0]})"
            )
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        return Destination(url, scheme, host, port, path, tuple(addresses))


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    seen: list[str] = []
    for *_, sockaddr in infos:
        if sockaddr[0] not in seen:
            seen.append(sockaddr[0])
    return seen


# --- signing ------------------------------------------------------------------------------


def signature(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


def verify(secret: str, header: str, body: bytes, *, tolerance: float = 300.0) -> bool:
    """For receivers (and tests): the signature is ours, and recent."""
    try:
        fields = dict(part.split("=", 1) for part in header.split(","))
        timestamp = int(fields["t"])
    except (ValueError, KeyError):
        return False
    if abs(time.time() - timestamp) > tolerance:
        return False
    return hmac.compare_digest(signature(secret, timestamp, body), header)


# --- delivering ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Attempt:
    delivered: bool
    status: int | None
    error: str | None


async def post_checked(
    policy: DestinationPolicy,
    url: str,
    *,
    headers: dict[str, str],
    body: bytes,
    timeout: float = 10.0,
    ca: Any = None,
) -> Attempt:
    """POST `body` to `url`: check the destination now, then send to the checked address
    (no fresh lookup), TLS verified against the name, no redirects followed. Used by
    webhooks and by A2A push notifications (#214)."""
    import httpx

    try:
        destination = await policy.check(url)
    except DestinationRefused as exc:
        return Attempt(False, None, str(exc))
    address = destination.addresses[0]
    netloc = f"[{address}]" if ":" in address else address
    host_header = destination.host
    if destination.port not in (443, 80):
        host_header = f"{destination.host}:{destination.port}"
    target = f"{destination.scheme}://{netloc}:{destination.port}{destination.path}"
    extensions = {"sni_hostname": destination.host} if destination.scheme == "https" else {}
    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=timeout,
            verify=ca if ca is not None else True,
            trust_env=False,
        ) as client:
            response = await client.post(
                target,
                content=body,
                headers={"Host": host_header, "Content-Type": "application/json", **headers},
                extensions=extensions,
            )
    except httpx.HTTPError as exc:
        return Attempt(False, None, f"{type(exc).__name__}: {exc}"[:300])
    if 200 <= response.status_code < 300:
        return Attempt(True, response.status_code, None)
    if 300 <= response.status_code < 400:
        return Attempt(False, response.status_code, "redirects aren't followed")
    return Attempt(False, response.status_code, f"the receiver answered {response.status_code}")


async def send(
    policy: DestinationPolicy,
    url: str,
    *,
    secret: str,
    event_type: str,
    event_id: str,
    attempt: int,
    body: bytes,
    timeout: float = 10.0,
    ca: Any = None,
) -> Attempt:
    """One webhook delivery attempt, signed with the webhook's secret."""
    headers = {
        "User-Agent": "agent-builder-webhooks",
        "Agent-Builder-Event": event_type,
        "Agent-Builder-Event-Id": event_id,
        "Agent-Builder-Delivery-Attempt": str(attempt),
        "Agent-Builder-Signature": signature(secret, int(time.time()), body),
    }
    return await post_checked(policy, url, headers=headers, body=body, timeout=timeout, ca=ca)


def event_body(event: dict[str, Any], attempt: int) -> bytes:
    return json.dumps({**event, "attempt": attempt}, sort_keys=True, separators=(",", ":")).encode()


def redacted(payload: dict[str, Any]) -> dict[str, Any]:
    """The delivery log's view of an event: the run's output, error details and what an
    emit sent (#200) hidden. The receiver got them; the log shows that it did."""
    data = dict(payload.get("data") or {})
    for key in ("output", "error", "payload"):
        if data.get(key) is not None:
            data[key] = "[redacted]"
    return {**payload, "data": data}


# --- the delivery log ---------------------------------------------------------------------


def delivery_id(webhook_id: str, event_id: str) -> str:
    """Stable per event and destination: replays and retries find the same delivery."""
    return "whd_" + hashlib.sha256(f"{webhook_id}:{event_id}".encode()).hexdigest()[:32]


class WebhookDeliveries:
    """Records events for the destinations that want them, and makes each attempt."""

    def __init__(
        self,
        db: Any,
        secrets: Any,
        policy: DestinationPolicy | None = None,
        *,
        backoff_seconds: float = 30.0,
    ) -> None:
        """`backoff_seconds`: the wait before the second attempt; each later wait doubles,
        up to an hour."""
        self.backoff_seconds = backoff_seconds
        self.db = db
        self.secrets = secrets  # the `webhooks` KV mount: <tenant>/<webhook>
        self.policy = policy or DestinationPolicy()

    async def record(
        self,
        tenant_id: str,
        *,
        event_id: str,
        event_type: str,
        execution_id: str,
        created_at: str,
        data: dict[str, Any],
        private: dict[str, Any],
    ) -> list[str]:
        """One delivery per active webhook that wants this event. `private` (the output,
        error details, an approval's payload) goes only to webhooks that asked for it."""
        async with self.db.tenant(tenant_id) as conn:
            hooks = await conn.fetch(
                """SELECT id, include_output FROM webhooks WHERE tenant_id = app_tenant()
                     AND status = 'active' AND $1 = ANY(events) ORDER BY id""",
                event_type,
            )
            ids = []
            for hook in hooks:
                payload = {
                    "id": event_id,
                    "type": event_type,
                    "created_at": created_at,
                    "data": {**data, **(private if hook["include_output"] else {})},
                }
                did = delivery_id(str(hook["id"]), event_id)
                await conn.execute(
                    """INSERT INTO webhook_deliveries (tenant_id, id, webhook_id, event_id,
                           event_type, execution_id, payload)
                       VALUES (app_tenant(), $1, $2, $3, $4, $5, $6::jsonb)
                       ON CONFLICT (tenant_id, id) DO NOTHING""",
                    did,
                    hook["id"],
                    event_id,
                    event_type,
                    execution_id,
                    json.dumps(payload),
                )
                ids.append(did)
        return ids

    async def attempt(self, tenant_id: str, delivery: str, attempt: int) -> Attempt:
        """One attempt, recorded in the log. A disabled or deleted webhook isn't sent to."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT d.payload, d.event_id, d.event_type, d.status, d.webhook_id,
                          w.url, w.status AS webhook_status
                   FROM webhook_deliveries d JOIN webhooks w
                     ON w.tenant_id = d.tenant_id AND w.id = d.webhook_id
                   WHERE d.tenant_id = app_tenant() AND d.id = $1""",
                delivery,
            )
        if row is None:
            return Attempt(False, None, "the webhook was deleted")
        if row["status"] == "delivered":
            return Attempt(True, None, None)  # an earlier attempt already got through
        if row["webhook_status"] != "active":
            outcome = Attempt(False, None, "the webhook is disabled")
        else:
            secret = await self.secrets.read(f"{tenant_id}/{row['webhook_id']}")
            if not secret or not secret.get("secret"):
                outcome = Attempt(False, None, "the webhook's signing secret is missing")
            else:
                payload = row["payload"]
                payload = json.loads(payload) if isinstance(payload, str) else payload
                outcome = await send(
                    self.policy,
                    row["url"],
                    secret=secret["secret"],
                    event_type=row["event_type"],
                    event_id=row["event_id"],
                    attempt=attempt,
                    body=event_body(payload, attempt),
                )
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE webhook_deliveries SET attempts = greatest(attempts, $2),
                       last_status = $3, last_error = $4, updated_at = now(),
                       status = CASE WHEN $5 THEN 'delivered' ELSE status END,
                       finished_at = CASE WHEN $5 THEN now() ELSE finished_at END
                   WHERE tenant_id = app_tenant() AND id = $1""",
                delivery,
                attempt,
                outcome.status,
                (outcome.error or "")[:500] or None,
                outcome.delivered,
            )
        return outcome

    async def give_up(self, tenant_id: str, delivery: str) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE webhook_deliveries SET status = 'failed', finished_at = now(),
                       updated_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1 AND status = 'pending'""",
                delivery,
            )
