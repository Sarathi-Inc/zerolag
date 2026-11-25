"""The runs index (ADR 0012 §4, #139).

The gateway `admit`s each run it starts and `observe`s runs as it sees them; the worker
records how each `finished`. `search` is what list_runs uses. A finished run's row
never moves back: a later, staler observation can't overwrite its outcome.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

TERMINAL = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True)
class RunRow:
    execution_id: str
    agent_id: str
    agent_version: str
    principal_id: str
    principal_kind: str
    status: str
    reason: str | None
    deadline_at: datetime
    created_at: datetime
    finished_at: datetime | None
    channel: str = "rest"  # where it was started from: rest, mcp, a2a or trigger (#191)
    context_id: str | None = None  # an A2A client's contextId (#206)
    state: bytes | None = None  # its read model, encrypted (#239): never shown as is

    def public(self) -> dict[str, Any]:
        return {
            "id": self.execution_id,
            "agent_id": self.agent_id,
            "agent_version": self.agent_version,
            "principal_id": self.principal_id,
            "status": self.status,
            "reason": self.reason,
            "deadline_at": self.deadline_at.isoformat(),
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "channel": self.channel,
            "context_id": self.context_id,
        }


class RunIndex:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def admit(
        self,
        tenant_id: str,
        execution_id: str,
        *,
        agent_id: str,
        agent_version: str,
        principal_id: str,
        principal_kind: str,
        idempotency_key: str | None,
        deadline_at: datetime,
        max_active: int | None = None,
        channel: str = "rest",
        context_id: str | None = None,
        trigger_name: str | None = None,  # the trigger that started it (ADR 0018)
    ) -> None:
        """Record a run the gateway is starting. A retry with the same idempotency key
        joins the same run, and the same row.

        With `max_active`, the tenant may have at most that many runs active (not yet
        finished, waiting ones included): over it, RateLimited. The count and the
        insert are one transaction under the tenant's lock, so two admissions can't
        both take the last slot (ADR 0012 §6, #140)."""
        from .limits import RateLimited

        async with self.db.tenant(tenant_id) as conn:
            if max_active is not None:
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('runs:' || app_tenant()::text))"
                )
                joined = await conn.fetchval(
                    "SELECT 1 FROM runs WHERE tenant_id = app_tenant() AND execution_id = $1",
                    execution_id,
                )
                if not joined:
                    active = await conn.fetchval(
                        """SELECT count(*) FROM runs WHERE tenant_id = app_tenant()
                             AND NOT (status = ANY($1::text[]))""",
                        list(TERMINAL),
                    )
                    if active >= max_active:
                        raise RateLimited(
                            f"the tenant already has {active} active runs (its limit)",
                            retry_after=30.0,
                        )
            await conn.execute(
                """INSERT INTO runs (tenant_id, execution_id, agent_id, agent_version,
                       principal_id, principal_kind, idempotency_key, deadline_at, channel,
                       context_id, trigger_name)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   ON CONFLICT (tenant_id, execution_id) DO NOTHING""",
                execution_id,
                agent_id,
                agent_version,
                principal_id,
                principal_kind,
                idempotency_key,
                deadline_at,
                channel,
                context_id,
                trigger_name,
            )

    async def observe(
        self, tenant_id: str, execution_id: str, status: str, reason: str | None = None
    ) -> None:
        """The last state the gateway saw. Never overwrites a finished run's outcome."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE runs SET status = $2, reason = coalesce($3, reason),
                       updated_at = now(),
                       finished_at = CASE WHEN $2 = ANY($4::text[])
                                          THEN coalesce(finished_at, now()) END
                   WHERE tenant_id = app_tenant() AND execution_id = $1
                     AND NOT (status = ANY($4::text[]))""",
                execution_id,
                status,
                reason,
                list(TERMINAL),
            )

    async def finished(
        self, tenant_id: str, execution_id: str, status: str, reason: str | None
    ) -> None:
        """The worker's record of how a run ended: authoritative."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE runs SET status = $2, reason = $3, updated_at = now(),
                       finished_at = CASE WHEN $2 = ANY($4::text[])
                                          THEN coalesce(finished_at, now()) END
                   WHERE tenant_id = app_tenant() AND execution_id = $1""",
                execution_id,
                status,
                reason,
                list(TERMINAL),
            )

    async def save_state(
        self,
        tenant_id: str,
        execution_id: str,
        seq: int,
        state: bytes,
        status: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """Save a run's read model (#239), unless a later one is saved already, and with
        it the status the runs list shows. True if this one was saved."""
        async with self.db.tenant(tenant_id) as conn:
            saved = await conn.fetchval(
                """UPDATE runs SET state = $3, state_seq = $2, updated_at = now(),
                       status = coalesce($4, status), reason = coalesce($5, reason),
                       finished_at = CASE WHEN coalesce($4, status) = ANY($6::text[])
                                          THEN coalesce(finished_at, now()) END
                   WHERE tenant_id = app_tenant() AND execution_id = $1 AND state_seq < $2
                   RETURNING 1""",
                execution_id,
                seq,
                state,
                status,
                reason,
                list(TERMINAL),
            )
        return bool(saved)

    async def get(self, tenant_id: str, execution_id: str) -> RunRow | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "SELECT * FROM runs WHERE tenant_id = app_tenant() AND execution_id = $1",
                execution_id,
            )
        return _row(row) if row else None

    async def outcomes(
        self, tenant_id: str, agent_id: str, *, hours: float = 24.0
    ) -> dict[str, dict[str, int]]:
        """Each version's runs of the agent, by status, admitted in the last `hours`: how a
        canary compares with the stable version (#37)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT agent_version, status, count(*) AS n FROM runs
                   WHERE tenant_id = app_tenant() AND agent_id = $1
                     AND created_at > now() - make_interval(secs => $2)
                   GROUP BY agent_version, status""",
                agent_id,
                hours * 3600,
            )
        found: dict[str, dict[str, int]] = {}
        for r in rows:
            found.setdefault(r["agent_version"], {})[r["status"]] = r["n"]
        return found

    async def search(
        self,
        tenant_id: str,
        *,
        principal_id: str | None = None,
        agent_id: str | None = None,
        agent_ids: list[str] | None = None,  # only these agents (a key limited to some)
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[RunRow], str | None]:
        """Newest first. `cursor` is the previous page's `next`."""
        after = _decode(cursor) if cursor else None
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM runs WHERE tenant_id = app_tenant()
                     AND ($1::text IS NULL OR principal_id = $1)
                     AND ($2::text IS NULL OR agent_id = $2)
                     AND ($3::text IS NULL OR status = $3)
                     AND ($4::timestamptz IS NULL OR (created_at, execution_id) < ($4, $5))
                     AND ($7::text[] IS NULL OR agent_id = ANY($7))
                   ORDER BY created_at DESC, execution_id DESC
                   LIMIT $6""",
                principal_id,
                agent_id,
                status,
                after[0] if after else None,
                after[1] if after else None,
                limit + 1,
                agent_ids,
            )
        page = [_row(r) for r in rows[:limit]]
        more = len(rows) > limit
        return page, _encode(page[-1]) if more and page else None


def _row(row: Any) -> RunRow:
    return RunRow(
        execution_id=row["execution_id"],
        agent_id=row["agent_id"],
        agent_version=row["agent_version"],
        principal_id=row["principal_id"],
        principal_kind=row["principal_kind"],
        status=row["status"],
        reason=row["reason"],
        deadline_at=row["deadline_at"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        channel=row["channel"],
        context_id=row["context_id"],
        state=row.get("state"),
    )


def _encode(row: RunRow) -> str:
    raw = json.dumps([row.created_at.isoformat(), row.execution_id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        created, execution_id = json.loads(raw)
        when = datetime.fromisoformat(created)
        return (when if when.tzinfo else when.replace(tzinfo=UTC)), str(execution_id)
    except (ValueError, TypeError) as exc:
        raise ValueError("not a valid cursor") from exc
