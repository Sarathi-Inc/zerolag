"""Checkpoint stores."""

from __future__ import annotations

from typing import Protocol

from .state import ExecutionRecord


class CheckpointStore(Protocol):
    def load(self, execution_id: str) -> ExecutionRecord | None: ...

    def save(self, record: ExecutionRecord) -> None: ...

    def find_by_idempotency_key(self, key: str, tenant_id: str | None = None) -> str | None:
        """Idempotency keys are scoped to a tenant: two tenants may use the same key."""
        ...


class InMemoryStore:
    """Keeps checkpoints as JSON text, which proves every checkpoint is serialisable.

    Records are copied in and out, so an engine can't change a stored checkpoint
    by mutating its own copy: exactly what a real database would guarantee.
    """

    def __init__(self) -> None:
        self._records: dict[str, str] = {}
        self._idempotency: dict[tuple[str | None, str], str] = {}
        self.saves = 0

    def load(self, execution_id: str) -> ExecutionRecord | None:
        text = self._records.get(execution_id)
        return ExecutionRecord.from_json(text) if text is not None else None

    def save(self, record: ExecutionRecord) -> None:
        self._records[record.execution_id] = record.to_json()
        if record.idempotency_key is not None:
            self._idempotency.setdefault(
                (record.tenant_id, record.idempotency_key), record.execution_id
            )
        self.saves += 1

    def find_by_idempotency_key(self, key: str, tenant_id: str | None = None) -> str | None:
        return self._idempotency.get((tenant_id, key))
