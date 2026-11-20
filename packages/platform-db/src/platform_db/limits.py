"""Model limits shared by every worker (ADR 0011 §6, #129), in the platform database.

* **Per provider**, set by the operator (`platform-db provider-limit`):
  - `requests_per_minute`, a token bucket refilled on read;
  - `max_concurrent` calls, as leases that expire, so a worker that dies mid-call
    can't hold a slot forever.

  A provider with no limits set is unlimited.
* **Each `acquire` is one transaction**, under a per-provider advisory lock, so two
  workers can't both take the last slot or token. Over a limit, it raises
  `RateLimited` with a retry-after: a call is refused early, never queued silently.

Tenants' daily and monthly budgets live with the ledger (`Ledger.set_budget`), and are
checked under the same lock as each hold.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .database import Database


class RateLimited(Exception):
    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Lease:
    provider: str
    id: str


class ProviderLimits:
    def __init__(self, db: Database, *, lease_seconds: float = 900.0) -> None:
        self.db = db
        self.lease_seconds = lease_seconds  # longer than any one model call

    async def set(
        self,
        provider: str,
        *,
        max_concurrent: int | None = None,
        requests_per_minute: float | None = None,
    ) -> None:
        """Set a provider's limits (an operator's role: the app may only read them)."""
        async with self.db.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO provider_limits (provider, max_concurrent, requests_per_minute)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (provider) DO UPDATE SET max_concurrent = $2,
                       requests_per_minute = $3, updated_at = now()""",
                provider,
                max_concurrent,
                requests_per_minute,
            )

    async def acquire(self, provider: str) -> Lease | None:
        """A slot for one call to `provider`, or RateLimited. None: no limits are set."""
        async with self.db.pool.acquire() as conn, conn.transaction():
            limits = await conn.fetchrow(
                """SELECT max_concurrent, requests_per_minute FROM provider_limits
                   WHERE provider = $1""",
                provider,
            )
            if limits is None:
                return None
            # One provider's slots and tokens, one transaction at a time.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('provider:' || $1))", provider
            )
            rpm = limits["requests_per_minute"]
            if rpm:
                await self._take_token(conn, provider, float(rpm))
            if limits["max_concurrent"]:
                live = await conn.fetchval(
                    """SELECT count(*) FROM provider_leases
                       WHERE provider = $1 AND expires_at > now()""",
                    provider,
                )
                if live >= limits["max_concurrent"]:
                    raise RateLimited(
                        f"{provider} already has {live} calls in flight (its limit)",
                        retry_after=1.0,
                    )
            lease = await conn.fetchval(
                """INSERT INTO provider_leases (provider, expires_at)
                   VALUES ($1, now() + make_interval(secs => $2)) RETURNING id""",
                provider,
                self.lease_seconds,
            )
            # Expired leases (a worker that died) are cleared as we go.
            await conn.execute(
                "DELETE FROM provider_leases WHERE provider = $1 AND expires_at <= now()", provider
            )
        return Lease(provider, str(lease))

    async def release(self, lease: Lease | None) -> None:
        if lease is None:
            return
        async with self.db.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM provider_leases WHERE provider = $1 AND id = $2",
                lease.provider,
                lease.id,
            )

    async def _take_token(self, conn, provider: str, rpm: float) -> None:  # type: ignore[no-untyped-def]
        per_second = rpm / 60.0
        capacity = max(1.0, rpm / 60.0 * 10)  # a burst of up to ten seconds' worth
        tokens = await conn.fetchval(
            """INSERT INTO provider_buckets (provider, tokens) VALUES ($1, $2)
               ON CONFLICT (provider) DO UPDATE SET
                   tokens = least($2, provider_buckets.tokens
                       + extract(epoch FROM now() - provider_buckets.refilled_at) * $3),
                   refilled_at = now()
               RETURNING tokens""",
            provider,
            capacity,
            per_second,
        )
        if tokens < 1:
            wait = math.ceil((1 - tokens) / per_second * 10) / 10
            raise RateLimited(f"{provider} is at {rpm:g} requests a minute", retry_after=wait)
        await conn.execute(
            "UPDATE provider_buckets SET tokens = tokens - 1 WHERE provider = $1", provider
        )
