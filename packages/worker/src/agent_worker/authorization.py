"""Rechecking a run's authorisation before renewing it (ADR 0012 §5, #141, acceptance #26).

A run's trusted context carries `authorized_until`. Once it has passed, the workflow
asks for a recheck before its next connector call, and the run goes on only if every
check holds *now*:

* the tenant is still active;
* a member is still a member (an admin hasn't removed them);
* an API key is still neither revoked nor expired;
* every connection the run is bound to is still active and usable by its principal.

Then the authorisation is renewed for another period. Otherwise the recheck refuses,
and the run stops before the call (`not_authorized`).
"""

from __future__ import annotations

import time
from typing import Any


class Refused(Exception):
    """The run is no longer authorised. The message is safe to record on the run."""


class Reauthorizer:
    def __init__(self, db: Any, connections: Any = None, *, seconds: float = 3600.0) -> None:
        self.db = db
        self.connections = connections  # agent_connections.ConnectionService
        self.seconds = seconds

    async def recheck(self, context: dict[str, Any]) -> float:
        """The renewed `authorized_until`, or Refused."""
        from platform_db import TenantUnavailable

        tenant = context["tenant_id"]
        principal = context["principal_id"]
        credential = context.get("credential")
        try:
            async with self.db.tenant(tenant) as conn:
                if context.get("principal_kind", "user") == "user":
                    removed = await conn.fetchval(
                        """SELECT removed_at IS NOT NULL FROM principals
                           WHERE tenant_id = app_tenant() AND kind = 'user'
                             AND external_id = $1""",
                        principal,
                    )
                    if removed is None:
                        raise Refused("the run's caller isn't a member of the tenant")
                    if removed:
                        raise Refused("the run's caller was removed from the tenant")
                if credential is not None:
                    key = await conn.fetchrow(
                        """SELECT revoked_at IS NOT NULL AS revoked,
                                  expires_at IS NOT NULL AND expires_at <= now() AS expired
                           FROM api_keys WHERE tenant_id = app_tenant() AND id::text = $1""",
                        credential,
                    )
                    if key is None or key["revoked"]:
                        raise Refused("the API key that started the run was revoked")
                    if key["expired"]:
                        raise Refused("the API key that started the run has expired")
        except TenantUnavailable:
            raise Refused("the tenant isn't active") from None
        for name, connection_id in sorted((context.get("connections") or {}).items()):
            if self.connections is None:
                raise Refused("this worker can't recheck the run's connections")
            from agent_connections import ConnectionNotFound

            try:
                connection = await self.connections.get(tenant, principal, connection_id)
            except ConnectionNotFound:
                raise Refused(f"'{name}': the connection is no longer usable") from None
            if connection.status != "active":
                raise Refused(f"'{name}': the connection is {connection.status}")
        return time.time() + self.seconds
