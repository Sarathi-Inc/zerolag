"""A2A push notification configs (ADR 0016 §6, amended in #214).

A caller asks for a task's updates to be sent to a URL of theirs, by the four config
operations or with the message that starts the task (`configuration.
taskPushNotificationConfig`). Here a config is checked and kept; the worker sends the
notifications (`agent_worker.a2a_push`).

* **Each is its caller's own:** only on a task they started, through that agent's
  endpoint; read, listed and deleted only by them. Anyone else's task isn't found.
* **The URL is checked as a webhook's is** (no private, loopback, link-local or
  metadata addresses, https unless the operator allows http), here and again at every
  delivery.
* **What authenticates the notifications is sealed:** the token and credentials the
  client gives are encrypted with the tenant's key, bound to tenant, task and config,
  and opened only by the worker that sends them. Reading a config back shows its URL
  and scheme, never them, as a webhook's secret is never shown again.
* **A few per task** (`MAX_CONFIGS`), kept `KEEP_DAYS` days, then deleted by retention.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from .identity import Identity

MAX_CONFIGS = 10
KEEP_DAYS = 30
MAX_ID = 200
MAX_SECRET = 4000


class PushConfigRefused(Exception):
    """A config that can't be kept. The message is safe to show."""


class PushConfigs:
    def __init__(self, db: Any, keys: Any, policy: Any = None) -> None:
        from agent_worker.webhooks import DestinationPolicy

        self.db = db
        self.keys = keys  # the tenant's transit key: seals what the client gave
        self.policy = policy or DestinationPolicy()

    async def create(
        self,
        identity: Identity,
        *,
        run_id: str,
        agent_id: str,
        context_id: str | None,
        config_id: str,
        url: str,
        token: str = "",
        scheme: str = "",
        credentials: str = "",
    ) -> dict[str, Any]:
        """Keep a config for a run the caller started (checked by the caller of this).
        The same ID again replaces it: a client retrying gets one config, not two."""
        from agent_worker.a2a_push import aad
        from agent_worker.files import seal
        from agent_worker.webhooks import DestinationRefused

        config_id = config_id or uuid.uuid4().hex
        if len(config_id) > MAX_ID:
            raise PushConfigRefused(f"a push config's id is at most {MAX_ID} characters")
        if len(token) > MAX_SECRET or len(credentials) > MAX_SECRET or len(scheme) > 100:
            raise PushConfigRefused("the token or the authentication is too long")
        if credentials and not scheme:
            raise PushConfigRefused("authentication credentials need a scheme, such as Bearer")
        try:
            await self.policy.check(url)
        except DestinationRefused as exc:
            raise PushConfigRefused(f"push notifications can't go there: {exc}") from None
        sealed = None
        if token or credentials:
            secrets = json.dumps({"token": token, "credentials": credentials}).encode()
            sealed = await seal(secrets, self.keys, aad(identity.tenant_id, run_id, config_id))
        async with self.db.tenant(identity.tenant_id) as conn:
            count = await conn.fetchval(
                """SELECT count(*) FROM a2a_push_configs WHERE tenant_id = app_tenant()
                     AND run_id = $1 AND id <> $2""",
                run_id,
                config_id,
            )
            if count >= MAX_CONFIGS:
                raise PushConfigRefused(f"a task takes at most {MAX_CONFIGS} push configs")
            row = await conn.fetchrow(
                """INSERT INTO a2a_push_configs (tenant_id, run_id, id, owner_id, agent_id,
                       context_id, url, auth_scheme, sealed, expires_at)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9)
                   ON CONFLICT (tenant_id, run_id, id) DO UPDATE SET url = EXCLUDED.url,
                       auth_scheme = EXCLUDED.auth_scheme, sealed = EXCLUDED.sealed,
                       expires_at = EXCLUDED.expires_at
                   WHERE a2a_push_configs.owner_id = EXCLUDED.owner_id
                   RETURNING run_id, id, url, auth_scheme""",
                run_id,
                config_id,
                identity.principal_id,
                agent_id,
                context_id,
                url,
                scheme or None,
                sealed,
                datetime.now(UTC) + timedelta(days=KEEP_DAYS),
            )
        if row is None:  # the same ID on the same task, someone else's: can't happen
            raise PushConfigRefused("that push config ID is taken")
        return _view(row)

    async def get(self, identity: Identity, run_id: str, config_id: str) -> dict[str, Any] | None:
        async with self.db.tenant(identity.tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT run_id, id, url, auth_scheme FROM a2a_push_configs
                   WHERE tenant_id = app_tenant() AND run_id = $1 AND id = $2
                     AND owner_id = $3 AND expires_at > now()""",
                run_id,
                config_id,
                identity.principal_id,
            )
        return None if row is None else _view(row)

    async def list(self, identity: Identity, run_id: str) -> list[dict[str, Any]]:
        async with self.db.tenant(identity.tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT run_id, id, url, auth_scheme FROM a2a_push_configs
                   WHERE tenant_id = app_tenant() AND run_id = $1 AND owner_id = $2
                     AND expires_at > now()
                   ORDER BY created_at, id""",
                run_id,
                identity.principal_id,
            )
        return [_view(r) for r in rows]

    async def delete(self, identity: Identity, run_id: str, config_id: str) -> None:
        """Gone at once, with its pending deliveries. Deleting it again is no error."""
        async with self.db.tenant(identity.tenant_id) as conn:
            await conn.execute(
                """DELETE FROM a2a_push_configs WHERE tenant_id = app_tenant()
                     AND run_id = $1 AND id = $2 AND owner_id = $3""",
                run_id,
                config_id,
                identity.principal_id,
            )


def _view(row: Any) -> dict[str, Any]:
    return {
        "task_id": row["run_id"],
        "id": row["id"],
        "url": row["url"],
        "scheme": row["auth_scheme"],
    }
