"""Registering webhooks (ADR 0012 §7, #142).

A destination is checked here, after DNS resolution, before it's stored; the worker
checks it again at every delivery (`agent_worker.webhooks`). Each webhook gets its own
signing secret, written to OpenBao and shown once: the gateway can't read it back.
"""

from __future__ import annotations

import json
import secrets as random
from typing import Any

from .identity import Identity
from .registry import require


class WebhookRefused(Exception):
    pass


class WebhookNotFound(Exception):
    pass


class Webhooks:
    def __init__(self, db: Any, secrets: Any, policy: Any = None) -> None:
        from agent_worker.webhooks import DestinationPolicy

        self.db = db
        self.secrets = secrets  # the `webhooks` KV mount, write-only for the gateway
        self.policy = policy or DestinationPolicy()

    async def create(
        self, identity: Identity, *, url: str, events: list[str], include_output: bool
    ) -> dict[str, Any]:
        from agent_worker.webhooks import EVENTS, DestinationRefused

        require(identity, "webhooks")
        unknown = sorted(set(events) - set(EVENTS))
        if unknown or not events:
            raise WebhookRefused(f"events must be some of {list(EVENTS)}")
        try:
            await self.policy.check(url)
        except DestinationRefused as exc:
            raise WebhookRefused(str(exc)) from None
        async with self.db.tenant(identity.tenant_id) as conn:
            webhook_id = str(
                await conn.fetchval(
                    """INSERT INTO webhooks (tenant_id, url, events, include_output, created_by)
                       VALUES (app_tenant(), $1, $2, $3, $4) RETURNING id""",
                    url,
                    sorted(set(events)),
                    include_output,
                    identity.principal_id,
                )
            )
        secret = random.token_urlsafe(32)
        try:
            await self.secrets.write(f"{identity.tenant_id}/{webhook_id}", {"secret": secret})
        except Exception:
            async with self.db.tenant(identity.tenant_id) as conn:
                await conn.execute(
                    "DELETE FROM webhooks WHERE tenant_id = app_tenant() AND id = $1::uuid",
                    webhook_id,
                )
            raise
        return {"id": webhook_id, "secret": secret}

    async def list(self, identity: Identity) -> list[dict[str, Any]]:
        require(identity, "webhooks")
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT id, url, events, include_output, status, created_by, created_at
                   FROM webhooks WHERE tenant_id = app_tenant() ORDER BY created_at"""
            )
        return [
            {**dict(r), "id": str(r["id"]), "created_at": r["created_at"].isoformat()} for r in rows
        ]

    async def delete(self, identity: Identity, webhook_id: str) -> None:
        require(identity, "webhooks")
        async with self.db.tenant(identity.tenant_id) as conn:
            try:
                done = await conn.execute(
                    "DELETE FROM webhooks WHERE tenant_id = app_tenant() AND id = $1::uuid",
                    webhook_id,
                )
            except Exception:  # not a UUID
                done = "DELETE 0"
        if not done.endswith(" 1"):
            raise WebhookNotFound(webhook_id)
        await self.secrets.delete(f"{identity.tenant_id}/{webhook_id}")

    async def deliveries(
        self, identity: Identity, webhook_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """The delivery log, newest first: the run's output and error details redacted."""
        from agent_worker.webhooks import redacted

        require(identity, "webhooks")
        async with self.db.tenant(identity.tenant_id) as conn:
            try:
                found = await conn.fetchval(
                    "SELECT 1 FROM webhooks WHERE tenant_id = app_tenant() AND id = $1::uuid",
                    webhook_id,
                )
            except Exception:
                found = None
            if not found:
                raise WebhookNotFound(webhook_id)
            rows = await conn.fetch(
                """SELECT id, event_id, event_type, execution_id, payload, status, attempts,
                          last_status, last_error, created_at, finished_at
                   FROM webhook_deliveries
                   WHERE tenant_id = app_tenant() AND webhook_id = $1::uuid
                   ORDER BY created_at DESC LIMIT $2""",
                webhook_id,
                limit,
            )
        out = []
        for r in rows:
            payload = r["payload"]
            payload = json.loads(payload) if isinstance(payload, str) else payload
            out.append(
                {
                    **{k: v for k, v in dict(r).items() if k != "payload"},
                    "payload": redacted(payload),
                    "created_at": r["created_at"].isoformat(),
                    "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
                }
            )
        return out
