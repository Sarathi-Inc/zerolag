"""The usage ledger (ADR 0011 §4, #126).

Credits are integer micro-credits in the database; this API takes and returns
`Decimal` credits. Each method is one transaction, scoped to its tenant (RLS):

* `reserve` holds an operation's maximum cost before it starts, with one conditional
  UPDATE of the account row, so concurrent reservations can't overdraw (#29). Reserving
  the same operation again returns the existing hold.
* `settle` records the usage event and charges its actual cost, releasing the rest of
  the hold (#31). A usage event's key is unique, so a duplicate delivery charges
  nothing and returns the first settlement (#30).
* `release` ends a hold that cost nothing (refused before it was sent).
* `mark_pending` keeps the full hold for an operation whose outcome is unknown: never
  zero (#32). `reconcile` settles it with what it really cost (an operator, or a
  provider's late usage); `settle_overdue` charges the full hold once it has been
  pending longer than the settlement window (24 hours). `pending` and `exposure` show
  what's unresolved, per account and per run.
* `grant` and `adjust` add entries; nothing is ever edited. A caller's `key` makes
  them idempotent.

Every entry names its tenant, payer account, agent version, execution, node, operation
and provider event (#33).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any

from .database import Database, TenantUnavailable, tenant_uuid

MICRO = Decimal(1_000_000)
# An unknown charge that nobody reconciles is settled in full after this (ADR 0011).
SETTLEMENT_WINDOW = timedelta(hours=24)


class InsufficientCredits(Exception):
    """The account can't cover the hold. Nothing was reserved."""


class BudgetExhausted(InsufficientCredits):
    """The tenant's daily or monthly budget can't cover the hold. Nothing was reserved."""


class LedgerError(Exception):
    pass


def to_micro(credits: Decimal | float | int | str) -> int:
    """Credits to micro-credits, rounded up: never undercharge."""
    value = Decimal(str(credits))
    if value < 0:
        raise ValueError("credits can't be negative here")
    return int((value * MICRO).to_integral_value(rounding=ROUND_CEILING))


def to_credits(micro: int) -> Decimal:
    return Decimal(micro) / MICRO


@dataclass(frozen=True)
class Balance:
    balance: Decimal  # every entry so far
    held: Decimal  # open reservations: held and pending
    available: Decimal  # what a new reservation may use


@dataclass(frozen=True)
class Exposure:
    """A run's charges so far, and the most it can still be charged (#34)."""

    charged: Decimal
    held: Decimal  # calls in flight
    pending: Decimal  # outcomes unknown: charged in full unless reconciled

    @property
    def at_most(self) -> Decimal:
        return self.charged + self.held + self.pending


@dataclass(frozen=True)
class Operation:
    """What a billable operation is, for its reservation and its entries (#33)."""

    operation_id: str
    kind: str = "model"  # model | connector | other
    execution_id: str | None = None
    agent_id: str | None = None
    agent_version: str | None = None
    node_id: str | None = None
    attempt: int | None = None


@dataclass(frozen=True)
class Reservation:
    id: str
    operation_id: str
    amount: Decimal
    status: str


@dataclass(frozen=True)
class Usage:
    key: str  # the provider's event ID, or our operation ID
    cost: Decimal
    provider: str | None = None
    model_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated: bool = False


class Ledger:
    def __init__(self, db: Database) -> None:
        self.db = db

    # --- accounts -----------------------------------------------------------------------

    async def account(self, tenant_id: object) -> str:
        """The tenant's account (owner pays, ADR 0011 §5), created on first use."""
        async with self.db.tenant(tenant_id) as conn:
            return await self._account(conn)

    async def _account(self, conn: Any) -> str:
        row = await conn.fetchval(
            "SELECT id FROM credit_accounts WHERE tenant_id = app_tenant() AND kind = 'tenant'"
        )
        if row is not None:
            return str(row)
        created = await conn.fetchval(
            """INSERT INTO credit_accounts (tenant_id) VALUES (app_tenant())
               ON CONFLICT (tenant_id) WHERE kind = 'tenant' DO NOTHING RETURNING id"""
        )
        if created is None:  # another transaction made it first
            created = await conn.fetchval(
                "SELECT id FROM credit_accounts WHERE tenant_id = app_tenant() AND kind = 'tenant'"
            )
        return str(created)

    async def balance(self, tenant_id: object) -> Balance:
        async with self.db.tenant(tenant_id) as conn:
            account = await self._account(conn)
            row = await conn.fetchrow(
                """SELECT balance, held FROM credit_accounts
                   WHERE tenant_id = app_tenant() AND id = $1""",
                account,
            )
        return Balance(
            to_credits(row["balance"]),
            to_credits(row["held"]),
            to_credits(row["balance"] - row["held"]),
        )

    # --- grants and adjustments ---------------------------------------------------------

    async def grant(
        self,
        tenant_id: object,
        credits: Decimal | int | str,
        *,
        reason: str,
        key: str | None = None,
    ) -> None:
        amount = to_micro(credits)
        if amount == 0:
            raise ValueError("a grant must be positive")
        await self._entry(tenant_id, "grant", amount, reason=reason, key=key)

    async def adjust(
        self, tenant_id: object, credits: Decimal | int | str, *, reason: str, key: str
    ) -> None:
        """A correction: positive credits back, negative more charged. Never an edit."""
        value = Decimal(str(credits))
        amount = to_micro(abs(value)) * (1 if value >= 0 else -1)
        await self._entry(tenant_id, "adjustment", amount, reason=reason, key=key)

    async def _entry(
        self, tenant_id: object, kind: str, amount: int, *, reason: str, key: str | None
    ) -> None:
        async with self.db.tenant(tenant_id) as conn:
            account = await self._account(conn)
            added = await conn.fetchval(
                """INSERT INTO ledger_entries (tenant_id, account_id, kind, amount, reason, key)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5)
                   ON CONFLICT (tenant_id, key) WHERE key IS NOT NULL DO NOTHING
                   RETURNING id""",
                account,
                kind,
                amount,
                reason,
                key,
            )
            if added is not None:
                await conn.execute(
                    """UPDATE credit_accounts SET balance = balance + $2
                       WHERE tenant_id = app_tenant() AND id = $1""",
                    account,
                    amount,
                )

    # --- the operation cycle ------------------------------------------------------------

    async def reserve(
        self, tenant_id: object, operation: Operation, credits: Decimal | float | str
    ) -> Reservation:
        """Hold `credits` for `operation`, or raise InsufficientCredits."""
        amount = to_micro(credits)
        async with self.db.tenant(tenant_id) as conn:
            existing = await self._reservation(conn, operation.operation_id)
            if existing is not None:
                return existing  # reserving again (a retried activity) changes nothing
            account = await self._account(conn)
            await self._within_budgets(conn, account, amount, operation.operation_id)
            # The check and the hold are one statement on the account row: two
            # concurrent reservations can't both see the same available balance.
            held = await conn.fetchval(
                """UPDATE credit_accounts SET held = held + $2
                   WHERE tenant_id = app_tenant() AND id = $1 AND balance - held >= $2
                   RETURNING held""",
                account,
                amount,
            )
            if held is None:
                raise InsufficientCredits(
                    f"{to_credits(amount)} credits aren't available for {operation.operation_id}"
                )
            row = await conn.fetchrow(
                """INSERT INTO reservations (tenant_id, account_id, operation_id, amount, kind,
                       execution_id, agent_id, agent_version, node_id, attempt)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8, $9)
                   RETURNING id, operation_id, amount, status""",
                account,
                operation.operation_id,
                amount,
                operation.kind,
                operation.execution_id,
                operation.agent_id,
                operation.agent_version,
                operation.node_id,
                operation.attempt,
            )
        return _reservation(row)

    async def _within_budgets(
        self, conn: Any, account: str, amount: int, operation_id: str
    ) -> None:
        """A tenant's daily and monthly limits (#129), under the account row's lock, so
        concurrent holds can't both fit under the same remaining budget."""
        budget = await conn.fetchrow(
            "SELECT daily_limit, monthly_limit FROM credit_budgets WHERE tenant_id = app_tenant()"
        )
        if budget is None or (budget["daily_limit"] is None and budget["monthly_limit"] is None):
            return
        await conn.execute(
            "SELECT 1 FROM credit_accounts WHERE tenant_id = app_tenant() AND id = $1 FOR UPDATE",
            account,
        )
        for period, limit in (("day", budget["daily_limit"]), ("month", budget["monthly_limit"])):
            if limit is None:
                continue
            spent = await conn.fetchval(
                """SELECT
                     coalesce((SELECT -sum(amount) FROM ledger_entries
                               WHERE tenant_id = app_tenant() AND kind = 'usage'
                                 AND created_at >= date_trunc($1, now())), 0)
                   + coalesce((SELECT sum(amount) FROM reservations
                               WHERE tenant_id = app_tenant() AND status IN ('held', 'pending')
                                 AND created_at >= date_trunc($1, now())), 0)""",
                period,
            )
            if spent + amount > limit:
                raise BudgetExhausted(
                    f"the tenant's {'daily' if period == 'day' else 'monthly'} budget of "
                    f"{to_credits(limit)} credits can't cover {operation_id}"
                )

    async def set_budget(
        self,
        tenant_id: object,
        *,
        daily: Decimal | int | str | None = None,
        monthly: Decimal | int | str | None = None,
    ) -> None:
        """A tenant's spending limits per UTC day and month (None: no limit)."""
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """INSERT INTO credit_budgets (tenant_id, daily_limit, monthly_limit)
                   VALUES (app_tenant(), $1, $2)
                   ON CONFLICT (tenant_id) DO UPDATE SET daily_limit = $1, monthly_limit = $2,
                       updated_at = now()""",
                None if daily is None else to_micro(daily),
                None if monthly is None else to_micro(monthly),
            )

    async def settle(self, tenant_id: object, operation_id: str, usage: Usage) -> Reservation:
        """Charge the actual cost and release the rest. A duplicate event charges nothing."""
        cost = to_micro(usage.cost)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT * FROM reservations
                   WHERE tenant_id = app_tenant() AND operation_id = $1 FOR UPDATE""",
                operation_id,
            )
            if row is None:
                raise LedgerError(f"no reservation for {operation_id}")
            recorded = await conn.fetchval(
                """INSERT INTO usage_events (tenant_id, key, reservation_id, provider, model_id,
                       input_tokens, output_tokens, estimated, cost)
                   VALUES (app_tenant(), $1, $2, $3, $4, $5, $6, $7, $8)
                   ON CONFLICT (tenant_id, key) DO NOTHING RETURNING key""",
                usage.key,
                row["id"],
                usage.provider,
                usage.model_id,
                usage.input_tokens,
                usage.output_tokens,
                usage.estimated,
                cost,
            )
            if recorded is None:  # delivered before: it was charged then
                return _reservation(row)
            if row["status"] not in ("held", "pending"):
                raise LedgerError(
                    f"{operation_id} is already {row['status']}: a second charge needs an "
                    "adjustment, not another settlement"
                )
            await conn.execute(
                """INSERT INTO ledger_entries (tenant_id, account_id, kind, amount, reservation_id,
                       usage_event_key, operation_id, execution_id, agent_id, agent_version,
                       node_id, provider_event_id)
                   VALUES (app_tenant(), $1, 'usage', $2, $3, $4, $5, $6, $7, $8, $9, $4)""",
                row["account_id"],
                -cost,
                row["id"],
                usage.key,
                operation_id,
                row["execution_id"],
                row["agent_id"],
                row["agent_version"],
                row["node_id"],
            )
            await conn.execute(
                """UPDATE credit_accounts SET balance = balance - $2, held = held - $3
                   WHERE tenant_id = app_tenant() AND id = $1""",
                row["account_id"],
                cost,
                row["amount"],
            )
            settled = await conn.fetchrow(
                """UPDATE reservations SET status = 'settled', closed_at = now()
                   WHERE tenant_id = app_tenant() AND id = $1
                   RETURNING id, operation_id, amount, status""",
                row["id"],
            )
        return _reservation(settled)

    async def release(self, tenant_id: object, operation_id: str) -> Reservation:
        """End a hold that cost nothing. Idempotent; a settled one stays settled."""
        return await self._close(tenant_id, operation_id, "released")

    async def mark_pending(self, tenant_id: object, operation_id: str) -> Reservation:
        """The outcome is unknown: keep the full hold until it's reconciled (#32)."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """UPDATE reservations SET status = 'pending', pending_since = now()
                   WHERE tenant_id = app_tenant() AND operation_id = $1 AND status = 'held'
                   RETURNING id, operation_id, amount, status""",
                operation_id,
            )
            if row is None:
                existing = await self._reservation(conn, operation_id)
                if existing is None:
                    raise LedgerError(f"no reservation for {operation_id}")
                return existing
        return _reservation(row)

    async def _close(self, tenant_id: object, operation_id: str, status: str) -> Reservation:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """UPDATE reservations SET status = $2, closed_at = now()
                   WHERE tenant_id = app_tenant() AND operation_id = $1
                     AND status IN ('held', 'pending')
                   RETURNING id, account_id, operation_id, amount, status""",
                operation_id,
                status,
            )
            if row is None:
                existing = await self._reservation(conn, operation_id)
                if existing is None:
                    raise LedgerError(f"no reservation for {operation_id}")
                return existing
            await conn.execute(
                """UPDATE credit_accounts SET held = held - $2
                   WHERE tenant_id = app_tenant() AND id = $1""",
                row["account_id"],
                row["amount"],
            )
        return _reservation(row)

    async def _reservation(self, conn: Any, operation_id: str) -> Reservation | None:
        row = await conn.fetchrow(
            """SELECT id, operation_id, amount, status FROM reservations
               WHERE tenant_id = app_tenant() AND operation_id = $1""",
            operation_id,
        )
        return _reservation(row) if row else None

    # --- reconciling uncertain charges (#128) -------------------------------------------

    async def reconcile(
        self,
        tenant_id: object,
        operation_id: str,
        *,
        charged: Decimal | int | str,
        by: str,
        reason: str,
    ) -> Reservation:
        """Settle a pending hold with what it really cost: an operator's decision, or a
        provider's late usage. `charged` 0 releases it. Who and why are recorded."""
        cost = to_micro(charged)
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT status FROM reservations
                   WHERE tenant_id = app_tenant() AND operation_id = $1""",
                operation_id,
            )
        if row is None:
            raise LedgerError(f"no reservation for {operation_id}")
        if row["status"] != "pending":
            raise LedgerError(f"{operation_id} is {row['status']}, not pending")
        if cost == 0:
            result = await self._close(tenant_id, operation_id, "released")
        else:
            result = await self.settle(
                tenant_id,
                operation_id,
                Usage(key=f"reconciled:{operation_id}", cost=to_credits(cost)),
            )
        await self._resolve(tenant_id, operation_id, by, reason)
        return result

    async def settle_overdue(
        self, tenant_id: object, *, older_than: timedelta = SETTLEMENT_WINDOW
    ) -> list[str]:
        """Charge pending holds older than the settlement window at their full amount:
        an unreconciled unknown charge is never zero. Returns their operation IDs."""
        async with self.db.tenant(tenant_id) as conn:
            overdue = await conn.fetch(
                """SELECT operation_id, amount FROM reservations
                   WHERE tenant_id = app_tenant() AND status = 'pending'
                     AND pending_since < now() - $1::interval
                   ORDER BY pending_since""",
                older_than,
            )
        settled = []
        for row in overdue:
            await self.settle(
                tenant_id,
                row["operation_id"],
                Usage(
                    key=f"overdue:{row['operation_id']}",
                    cost=to_credits(row["amount"]),
                    estimated=True,
                ),
            )
            await self._resolve(
                tenant_id,
                row["operation_id"],
                "settlement window",
                f"unreconciled after {older_than}: charged the full hold",
            )
            settled.append(row["operation_id"])
        return settled

    async def settle_overdue_everywhere(
        self, *, older_than: timedelta = SETTLEMENT_WINDOW
    ) -> dict[str, list[str]]:
        """`settle_overdue` for every tenant: the scheduled job."""
        async with self.db.pool.acquire() as conn:
            tenants = await conn.fetchval("SELECT array(SELECT list_tenant_ids())")
        done = {}
        for tenant in tenants or []:
            try:
                settled = await self.settle_overdue(str(tenant), older_than=older_than)
            except TenantUnavailable:  # being deleted
                continue
            if settled:
                done[str(tenant)] = settled
        return done

    async def _resolve(self, tenant_id: object, operation_id: str, by: str, reason: str) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                """UPDATE reservations SET resolved_by = $2, resolution = $3
                   WHERE tenant_id = app_tenant() AND operation_id = $1""",
                operation_id,
                by[:200],
                reason[:500],
            )

    async def pending(self, tenant_id: object, *, execution_id: str | None = None) -> list[dict]:
        """Pending holds: charges whose outcome isn't known yet (per run, or all)."""
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT operation_id, execution_id, node_id, amount, pending_since
                   FROM reservations WHERE tenant_id = app_tenant() AND status = 'pending'
                     AND ($1::text IS NULL OR execution_id = $1)
                   ORDER BY pending_since""",
                execution_id,
            )
        return [{**dict(r), "credits": to_credits(r["amount"])} for r in rows]

    async def exposure(self, tenant_id: object, execution_id: str) -> Exposure:
        """What a run has been charged, and what it may still be charged: its open holds.
        After a limit or a cancellation, nothing more than `held + pending` can land."""
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                """SELECT
                     coalesce(sum(amount) FILTER (WHERE status = 'held'), 0) AS held,
                     coalesce(sum(amount) FILTER (WHERE status = 'pending'), 0) AS pending
                   FROM reservations WHERE tenant_id = app_tenant() AND execution_id = $1""",
                execution_id,
            )
            charged = await conn.fetchval(
                """SELECT coalesce(-sum(amount), 0) FROM ledger_entries
                   WHERE tenant_id = app_tenant() AND execution_id = $1 AND kind = 'usage'""",
                execution_id,
            )
        return Exposure(to_credits(charged), to_credits(row["held"]), to_credits(row["pending"]))

    # --- what happened ------------------------------------------------------------------

    async def entries(self, tenant_id: object, *, execution_id: str | None = None) -> list[dict]:
        async with self.db.tenant(tenant_id) as conn:
            rows = await conn.fetch(
                """SELECT * FROM ledger_entries WHERE tenant_id = app_tenant()
                     AND ($1::text IS NULL OR execution_id = $1)
                   ORDER BY created_at, id""",
                execution_id,
            )
        return [
            {
                **dict(r),
                "credits": to_credits(r["amount"]),
                "tenant_id": tenant_uuid(r["tenant_id"]),
            }
            for r in rows
        ]


def _reservation(row: Any) -> Reservation:
    return Reservation(
        id=str(row["id"]),
        operation_id=row["operation_id"],
        amount=to_credits(row["amount"]),
        status=row["status"],
    )
