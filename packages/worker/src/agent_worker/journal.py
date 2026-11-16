"""The connector operation journal (technical guide §10, #56).

Third-party APIs give no universal exactly-once guarantee, so every external
write is journaled durably, keyed by a stable `operation_id`:

    prepared ──► submitted ──► confirmed
                     │    └──► failed
                     └──────► uncertain ──► reconciling ──► confirmed | failed
                                      └───────────────────► manual_review

* `prepared`: the intent and canonical request are recorded before dispatch.
* `submitted`: dispatch has begun; the provider may have received it.
* `uncertain`: the outcome can't be known from the response path (the call
  crashed, or a previous attempt never recorded its result). It is never
  retried blindly.

Every status change is a compare-and-set on the current status, so two workers
can't both move an operation forward.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol


class OperationStatus(StrEnum):
    PREPARED = "prepared"
    SUBMITTED = "submitted"
    CONFIRMED = "confirmed"
    UNCERTAIN = "uncertain"
    RECONCILING = "reconciling"
    FAILED = "failed"
    MANUAL_REVIEW = "manual_review"


S = OperationStatus
TRANSITIONS: dict[OperationStatus, set[OperationStatus]] = {
    S.PREPARED: {S.SUBMITTED},
    S.SUBMITTED: {S.CONFIRMED, S.FAILED, S.UNCERTAIN},
    S.UNCERTAIN: {S.RECONCILING, S.MANUAL_REVIEW},
    S.RECONCILING: {S.CONFIRMED, S.FAILED, S.MANUAL_REVIEW},
    S.CONFIRMED: set(),
    S.FAILED: set(),
    S.MANUAL_REVIEW: {S.RECONCILING},
}


class InvalidTransition(Exception):
    """The operation isn't in the status the change expected (another worker moved it?)."""


@dataclass(frozen=True)
class Operation:
    operation_id: str
    execution_id: str
    instance: str
    node_id: str
    connector: str
    action: str
    idempotency_key: str
    request_hash: str
    status: OperationStatus = OperationStatus.PREPARED
    tenant_id: str | None = None  # from trusted run context (#76); required in PostgreSQL
    principal_id: str | None = None  # who the run acts for, from the same context
    connection_id: str | None = None  # bound by the connection service in phase 4
    provider_reference: str | None = None
    response: Any = None
    error: dict[str, Any] | None = None
    attempts: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class OperationJournal(Protocol):
    """Operations are scoped to their tenant: the same ID in two tenants is two operations."""

    async def begin(self, op: Operation) -> Operation:
        """Record `op` as prepared, or return the existing operation with the same ID."""
        ...

    async def transition(
        self,
        operation_id: str,
        expected: OperationStatus,
        new: OperationStatus,
        *,
        tenant_id: str | None = None,
        **fields: Any,
    ) -> Operation:
        """Move from `expected` to `new`, setting `fields`. Raises InvalidTransition."""
        ...

    async def get(self, operation_id: str, *, tenant_id: str | None = None) -> Operation | None: ...


def _check(current: OperationStatus, expected: OperationStatus, new: OperationStatus) -> None:
    if current is not expected:
        raise InvalidTransition(f"operation is {current.value}, not {expected.value}")
    if new not in TRANSITIONS[expected]:
        raise InvalidTransition(f"{expected.value} can't become {new.value}")


class InMemoryOperationJournal:
    """For tests. Same rules as the PostgreSQL journal, keyed by (tenant, operation)."""

    def __init__(self) -> None:
        self.operations: dict[tuple[str | None, str], Operation] = {}

    async def begin(self, op: Operation) -> Operation:
        return self.operations.setdefault((op.tenant_id, op.operation_id), op)

    async def transition(
        self,
        operation_id: str,
        expected: OperationStatus,
        new: OperationStatus,
        *,
        tenant_id: str | None = None,
        **fields: Any,
    ) -> Operation:
        current = self.operations.get((tenant_id, operation_id))
        if current is None:
            raise InvalidTransition(f"no operation {operation_id}")
        _check(current.status, expected, new)
        updated = replace(current, status=new, updated_at=datetime.now(UTC), **fields)
        self.operations[(tenant_id, operation_id)] = updated
        return updated

    async def get(self, operation_id: str, *, tenant_id: str | None = None) -> Operation | None:
        return self.operations.get((tenant_id, operation_id))


_COLUMNS = (
    "operation_id, tenant_id, execution_id, instance, node_id, connection_id, connector, "
    "action, idempotency_key, request_hash, status, provider_reference, response, error, "
    "attempts, created_at, updated_at, principal_id"
)
_UPDATABLE = {"provider_reference", "response", "error", "attempts"}


class PostgresOperationJournal:
    """The journal in the platform PostgreSQL (separate from Temporal's, ADR 0005).

    Every statement runs inside its tenant (`Database.tenant`), so row-level
    security keeps one tenant's operations invisible to another (ADR 0007). An
    operation without a tenant raises `TenantRequired`.
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @property
    def pool(self) -> Any:
        return self.db.pool

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        schema: str | None = None,
        role: str | None = None,
        min_size: int = 1,
        max_size: int = 10,
    ) -> PostgresOperationJournal:
        """Connect to a migrated database (`platform-db migrate`, #74).

        The journal never creates its table: migrations run separately, as the
        owner role (ADR 0007). `schema` and `role` are for tests and tooling
        (see `platform_db.Database.connect`).
        """
        from platform_db import Database

        db = await Database.connect(
            dsn, schema=schema, role=role, min_size=min_size, max_size=max_size
        )
        try:
            async with db.pool.acquire() as conn:
                exists = await conn.fetchval(
                    "SELECT to_regclass('connector_operations') IS NOT NULL"
                )
        except BaseException:
            await db.close()
            raise
        if not exists:
            await db.close()
            raise RuntimeError(
                "connector_operations doesn't exist: run `platform-db migrate` first"
            )
        return cls(db)

    async def close(self) -> None:
        await self.db.close()

    async def begin(self, op: Operation) -> Operation:
        async with self.db.tenant(op.tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                INSERT INTO connector_operations ({_COLUMNS})
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9,
                        $10, $11, $12, $13, $14, $15, $16, $17, $18)
                ON CONFLICT (tenant_id, operation_id) DO NOTHING
                RETURNING {_COLUMNS}
                """,  # noqa: S608 - only constant column names are interpolated
                op.operation_id,
                op.tenant_id,
                op.execution_id,
                op.instance,
                op.node_id,
                op.connection_id,
                op.connector,
                op.action,
                op.idempotency_key,
                op.request_hash,
                op.status.value,
                op.provider_reference,
                _json(op.response),
                _json(op.error),
                op.attempts,
                op.created_at,
                op.updated_at,
                op.principal_id,
            )
            if row is None:  # it already existed
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM connector_operations WHERE operation_id = $1",  # noqa: S608
                    op.operation_id,
                )
        return _operation(row)

    async def transition(
        self,
        operation_id: str,
        expected: OperationStatus,
        new: OperationStatus,
        *,
        tenant_id: str | None = None,
        **fields: Any,
    ) -> Operation:
        if new not in TRANSITIONS[expected]:
            raise InvalidTransition(f"{expected.value} can't become {new.value}")
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields can't be updated: {sorted(unknown)}")
        sets = ["status = $3", "updated_at = now()"]
        args: list[Any] = [operation_id, expected.value, new.value]
        for name, value in fields.items():
            args.append(_json(value) if name in ("response", "error") else value)
            sets.append(f"{name} = ${len(args)}")
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE connector_operations SET {", ".join(sets)}
                WHERE operation_id = $1 AND status = $2
                RETURNING {_COLUMNS}
                """,  # noqa: S608 - names come from _UPDATABLE, values are parameters
                *args,
            )
            if row is None:
                current = await conn.fetchval(
                    "SELECT status FROM connector_operations WHERE operation_id = $1",
                    operation_id,
                )
                raise InvalidTransition(
                    f"operation is {current or 'missing'}, not {expected.value}"
                )
        return _operation(row)

    async def get(self, operation_id: str, *, tenant_id: str | None = None) -> Operation | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM connector_operations WHERE operation_id = $1",  # noqa: S608
                operation_id,
            )
        return _operation(row) if row is not None else None


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True)


def _operation(row: Any) -> Operation:
    data = dict(row)
    data["status"] = OperationStatus(data["status"])
    if data["tenant_id"] is not None:
        data["tenant_id"] = str(data["tenant_id"])
    for name in ("response", "error"):
        if data[name] is not None:
            data[name] = json.loads(data[name])
    return Operation(**data)
