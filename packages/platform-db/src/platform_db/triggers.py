"""Triggers, and what each firing did (ADR 0018, #241)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

FAILURES_TO_PAUSE = 3  # in a row (ADR 0018 §6)
KEPT_FIRINGS = 100  # a trigger's newest firings; older ones go


@dataclass
class TriggerRow:
    agent_id: str
    name: str
    kind: str
    version: str
    config: dict[str, Any]
    owner_id: str
    owner_roles: list[str]
    approver_roles: list[str]
    authorized_until: datetime
    state: str
    paused_reason: str | None
    failures: int
    position: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_checked_at: datetime | None = None  # #277: its last poll, and what it found
    last_check: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "kind": self.kind,
            "version": self.version,
            "config": self.config,
            "owner": self.owner_id,
            "state": self.state,
            "paused_reason": self.paused_reason,
            "failures": self.failures,
            "authorized_until": self.authorized_until.isoformat(),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_checked_at": self.last_checked_at.isoformat() if self.last_checked_at else None,
            "last_check": self.last_check,
        }


def _row(r: Any) -> TriggerRow:
    def loaded(value: Any) -> dict[str, Any]:
        return json.loads(value) if isinstance(value, str) else dict(value or {})

    return TriggerRow(
        agent_id=r["agent_id"],
        name=r["name"],
        kind=r["kind"],
        version=r["version"],
        config=loaded(r["config"]),
        owner_id=r["owner_id"],
        owner_roles=list(r["owner_roles"]),
        approver_roles=list(r["approver_roles"]),
        authorized_until=r["authorized_until"],
        state=r["state"],
        paused_reason=r["paused_reason"],
        failures=r["failures"],
        position=loaded(r["position"]),
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        last_checked_at=r["last_checked_at"],
        last_check=r["last_check"],
    )


class TriggerStore:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def turn_on(
        self,
        tenant_id: str,
        agent_id: str,
        name: str,
        *,
        kind: str,
        version: str,
        config: dict[str, Any],
        owner_id: str,
        owner_roles: list[str],
        approver_roles: list[str],
        authorized_until: datetime,
    ) -> TriggerRow:
        """On, owned by whoever turned it on, with their roles trusted until
        `authorized_until`. Turning it on again renews that, resets its failures, and
        may hand it to someone else; its saved position is kept."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """INSERT INTO triggers (tenant_id, agent_id, name, kind, version, config,
                       owner_id, owner_roles, approver_roles, authorized_until)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9)
                   ON CONFLICT (tenant_id, agent_id, name) DO UPDATE SET kind = $3,
                       version = $4, config = $5::jsonb, owner_id = $6, owner_roles = $7,
                       approver_roles = $8, authorized_until = $9, state = 'on',
                       paused_reason = NULL, failures = 0, updated_at = now()
                   RETURNING *""",
                agent_id,
                name,
                kind,
                version,
                json.dumps(config),
                owner_id,
                sorted(owner_roles),
                sorted(approver_roles),
                authorized_until,
            )
        return _row(row)

    async def get(self, tenant_id: str, agent_id: str, name: str) -> TriggerRow | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT * FROM triggers WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND name = $2""",
                agent_id,
                name,
            )
        return _row(row) if row else None

    async def list(
        self, tenant_id: str, *, owner_id: str | None = None, agent_id: str | None = None
    ) -> list[TriggerRow]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM triggers WHERE tenant_id = app_tenant()
                     AND ($1::text IS NULL OR owner_id = $1)
                     AND ($2::text IS NULL OR agent_id = $2)
                   ORDER BY agent_id, name""",
                owner_id,
                agent_id,
            )
        return [_row(r) for r in rows]

    async def pause(self, tenant_id: str, agent_id: str, name: str, reason: str) -> bool:
        async with self.db.tenant(tenant_id) as conn:
            done = await conn.fetchval(
                """UPDATE triggers SET state = 'paused', paused_reason = $3, updated_at = now()
                   WHERE tenant_id = app_tenant() AND agent_id = $1 AND name = $2
                   RETURNING 1""",
                agent_id,
                name,
                reason[:500],
            )
        return bool(done)

    async def update_config(
        self, tenant_id: str, agent_id: str, name: str, version: str, config: dict[str, Any]
    ) -> None:
        """A release changed the trigger: it fires as the new version declares it."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE triggers SET version = $3, config = $4::jsonb, updated_at = now()
                   WHERE tenant_id = app_tenant() AND agent_id = $1 AND name = $2""",
                agent_id,
                name,
                version,
                json.dumps(config),
            )

    async def delete(self, tenant_id: str, agent_id: str, name: str) -> bool:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """DELETE FROM trigger_firings WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND name = $2""",
                agent_id,
                name,
            )
            done = await conn.fetchval(
                """DELETE FROM triggers WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND name = $2 RETURNING 1""",
                agent_id,
                name,
            )
        return bool(done)

    async def checked(self, tenant_id: str, agent_id: str, name: str, what: str) -> None:
        """It just checked (#277), and found this: shown even when it started no run."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE triggers SET last_checked_at = now(), last_check = $3
                   WHERE tenant_id = app_tenant() AND agent_id = $1 AND name = $2""",
                agent_id,
                name,
                what[:300],
            )

    async def save_position(
        self, tenant_id: str, agent_id: str, name: str, position: dict[str, Any]
    ) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE triggers SET position = $3::jsonb, updated_at = now()
                   WHERE tenant_id = app_tenant() AND agent_id = $1 AND name = $2""",
                agent_id,
                name,
                json.dumps(position),
            )

    # --- firings -----------------------------------------------------------------------

    async def record(
        self,
        tenant_id: str,
        agent_id: str,
        name: str,
        firing_key: str,
        outcome: str,
        *,
        scheduled_at: datetime | None = None,
        reason: str | None = None,
        run_id: str | None = None,
    ) -> int:
        """Record what a firing did, and count failures in a row: a failed run or a
        refused firing adds one, a succeeded run resets them. Returns the count. A
        firing recorded again (a retried activity) updates its own row."""
        async with self.db.tenant(tenant_id) as conn:  # one transaction
            await conn.execute(  # firings of one trigger count one at a time
                """SELECT 1 FROM triggers WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND name = $2 FOR UPDATE""",
                agent_id,
                name,
            )
            previous = await conn.fetchval(
                """SELECT outcome FROM trigger_firings WHERE tenant_id = app_tenant()
                         AND agent_id = $1 AND name = $2 AND firing_key = $3""",
                agent_id,
                name,
                firing_key,
            )
            await conn.execute(
                """INSERT INTO trigger_firings (tenant_id, agent_id, name, firing_key,
                           scheduled_at, outcome, reason, run_id)
                       VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7)
                       ON CONFLICT (tenant_id, agent_id, name, firing_key) DO UPDATE SET
                           outcome = $5, reason = coalesce($6, trigger_firings.reason),
                           run_id = coalesce($7, trigger_firings.run_id), updated_at = now()""",
                agent_id,
                name,
                firing_key,
                scheduled_at,
                outcome,
                reason[:500] if reason else None,
                run_id,
            )
            counted = previous in ("failed", "refused", "succeeded")  # already counted
            if outcome in ("failed", "refused") and not counted:
                change = "failures + 1"
            elif outcome == "succeeded" and not counted:
                change = "0"
            else:
                change = "failures"
            failures = await conn.fetchval(
                f"""UPDATE triggers SET failures = {change}, updated_at = now()
                        WHERE tenant_id = app_tenant() AND agent_id = $1 AND name = $2
                        RETURNING failures""",  # noqa: S608 - one of three fixed expressions
                agent_id,
                name,
            )
            await conn.execute(
                """DELETE FROM trigger_firings WHERE tenant_id = app_tenant()
                         AND agent_id = $1 AND name = $2 AND firing_key NOT IN (
                           SELECT firing_key FROM trigger_firings WHERE tenant_id = app_tenant()
                             AND agent_id = $1 AND name = $2 ORDER BY created_at DESC LIMIT $3)""",
                agent_id,
                name,
                KEPT_FIRINGS,
            )
        return failures or 0

    async def firings(
        self, tenant_id: str, agent_id: str, name: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT firing_key, scheduled_at, outcome, reason, run_id, created_at
                   FROM trigger_firings WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND name = $2 ORDER BY created_at DESC LIMIT $3""",
                agent_id,
                name,
                limit,
            )
        return [
            {
                "key": r["firing_key"],
                "scheduled_at": r["scheduled_at"].isoformat() if r["scheduled_at"] else None,
                "outcome": r["outcome"],
                "reason": r["reason"],
                "run_id": r["run_id"],
                "at": r["created_at"].isoformat(),
            }
            for r in rows
        ]
