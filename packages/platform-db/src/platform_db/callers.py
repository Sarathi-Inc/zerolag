"""Limits per caller and per tenant (ADR 0012 §6, #140).

* **Requests a minute, per caller:** an API key, or a member. A token bucket per caller
  in the platform database, refilled on read, under the caller's row lock: every
  gateway sees the same bucket. Over it, `RateLimited` with a retry-after.
* **Active runs, per tenant:** checked when a run is admitted (`RunIndex.admit`).
* **The plan's limits:** they only tighten a spec's (`agent_engine.plans`).

A tenant's own settings (`platform-db tenant-limits`) override the gateway's defaults.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .limits import RateLimited

# The limits a plan may tighten: the same as agent_engine.plans.PLAN_LIMITS (a test
# keeps them equal), so this package needs no engine.
PLAN_LIMITS = (
    "max_duration_seconds",
    "max_cost_credits",
    "max_model_tokens",
    "max_connector_calls",
    "max_parallel_nodes",
    "max_payload_bytes",
)


def check_plan(plan: dict[str, Any]) -> dict[str, float | int]:
    unknown = sorted(set(plan) - set(PLAN_LIMITS))
    if unknown:
        raise ValueError(f"a plan can't limit {unknown}; it may limit {list(PLAN_LIMITS)}")
    for name, value in plan.items():
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            raise ValueError(f"{name} must be a positive number, not {value!r}")
    return {n: (v if n == "max_cost_credits" else int(v)) for n, v in plan.items()}


POOL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$")


@dataclass(frozen=True)
class TenantLimits:
    requests_per_minute: float | None
    max_active_runs: int | None
    plan: dict[str, Any] = field(default_factory=dict)
    worker_pool: str | None = None  # a dedicated pool's name (#223); None: shared workers


class CallerLimits:
    def __init__(
        self,
        db: Any,
        *,
        requests_per_minute: float | None = 120.0,
        max_active_runs: int | None = 100,
    ) -> None:
        """The defaults apply to tenants without settings of their own; None: unlimited."""
        self.db = db
        self.default = TenantLimits(requests_per_minute, max_active_runs)

    async def limits(self, tenant_id: str) -> TenantLimits:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT requests_per_minute, max_active_runs, plan, worker_pool
                   FROM tenant_limits WHERE tenant_id = app_tenant()"""
            )
        if row is None:
            return self.default
        plan = row["plan"]
        return TenantLimits(
            row["requests_per_minute"] or self.default.requests_per_minute,
            row["max_active_runs"] or self.default.max_active_runs,
            json.loads(plan) if isinstance(plan, str) else dict(plan or {}),
            row["worker_pool"],
        )

    async def take(self, tenant_id: str, caller: str, limits: TenantLimits | None = None) -> None:
        """One request from `caller`, or RateLimited."""
        limits = limits or await self.limits(tenant_id)
        rpm = limits.requests_per_minute
        if not rpm:
            return
        per_second = rpm / 60.0
        capacity = max(1.0, per_second * 10)  # a burst of up to ten seconds' worth
        async with self.db.tenant(tenant_id) as conn:
            # The upsert locks the caller's row until this transaction ends, so a second
            # request for the same caller waits and then sees the spent token (and two
            # first requests can't both insert: one waits on the key).
            tokens = await conn.fetchval(
                """INSERT INTO caller_buckets (tenant_id, caller, tokens)
                   VALUES (app_tenant(), $1, $2)
                   ON CONFLICT (tenant_id, caller) DO UPDATE SET
                       tokens = least($2, caller_buckets.tokens
                           + extract(epoch FROM now() - caller_buckets.refilled_at) * $3),
                       refilled_at = now()
                   RETURNING tokens""",
                caller,
                capacity,
                per_second,
            )
            if tokens < 1:
                wait = max(1, math.ceil((1 - tokens) / per_second))
                raise RateLimited(f"over {rpm:g} requests a minute", retry_after=float(wait))
            await conn.execute(
                """UPDATE caller_buckets SET tokens = tokens - 1
                   WHERE tenant_id = app_tenant() AND caller = $1""",
                caller,
            )

    async def set_pool(self, tenant_id: str, pool: str | None) -> None:
        """An operator gives a tenant a dedicated worker pool, or (None) shared workers
        again (#223). New runs go there; runs already started stay where they are."""
        if pool is not None and not POOL.match(pool):
            raise ValueError(f"not a pool name: {pool!r} (a DNS label, up to 32 characters)")
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """INSERT INTO tenant_limits (tenant_id, worker_pool) VALUES (app_tenant(), $1)
                   ON CONFLICT (tenant_id) DO UPDATE SET worker_pool = $1, updated_at = now()""",
                pool,
            )

    async def set_conversation_retention(self, tenant_id: str, days: int | None) -> None:
        """An operator sets how long a tenant keeps conversations after their last
        message (ADR 0020 §4): 1 to 365 days; None, the default (30)."""
        if days is not None and not 1 <= days <= 365:
            raise ValueError("conversation retention is 1 to 365 days")
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """INSERT INTO tenant_limits (tenant_id, conversation_retention_days)
                   VALUES (app_tenant(), $1)
                   ON CONFLICT (tenant_id) DO UPDATE SET conversation_retention_days = $1,
                       updated_at = now()""",
                days,
            )

    async def set(
        self,
        tenant_id: str,
        *,
        requests_per_minute: float | None = None,
        max_active_runs: int | None = None,
        plan: dict[str, Any] | None = None,
    ) -> None:
        """An operator sets a tenant's limits (the app may only read them)."""
        checked = check_plan(plan or {})
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """INSERT INTO tenant_limits (tenant_id, requests_per_minute, max_active_runs,
                       plan) VALUES (app_tenant(), $1, $2, $3::jsonb)
                   ON CONFLICT (tenant_id) DO UPDATE SET requests_per_minute = $1,
                       max_active_runs = $2, plan = $3::jsonb, updated_at = now()""",
                requests_per_minute,
                max_active_runs,
                json.dumps(checked),
            )
