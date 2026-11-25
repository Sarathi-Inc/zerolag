"""Durable run state: the execution record and its journal.

Everything here is plain JSON data so a checkpoint can be stored anywhere. The
journal maps a node *instance* (a node ID, prefixed by the branch or foreach
item it runs in) to what happened to it. Resuming a run replays the graph and
reuses journaled results instead of running those nodes again.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"  # paused on an approval or wait node
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_RECONCILIATION = "needs_reconciliation"  # a side effect's outcome is unknown (§10)

    @property
    def terminal(self) -> bool:
        return self in {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}


class FailureReason(StrEnum):
    """Why a node or run failed. The guide treats these as distinct outcomes (§6)."""

    NON_RETRYABLE = "non_retryable"
    RETRY_EXHAUSTED = "retry_exhausted"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


@dataclass
class ExecutionRecord:
    execution_id: str
    agent_id: str
    agent_version: str
    idempotency_key: str | None
    input: dict[str, Any]
    started_at: float
    deadline_at: float
    status: RunStatus = RunStatus.RUNNING
    output: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    journal: dict[str, dict[str, Any]] = field(default_factory=dict)
    trace: list[dict[str, Any]] = field(default_factory=list)
    # Budget held by calls in flight, by node instance (§14). Released when the call ends.
    reservations: dict[str, dict[str, float]] = field(default_factory=dict)
    # The trusted execution envelope (RunContext.as_dict()), set at admission only (#76).
    context: dict[str, Any] | None = None
    # A chat agent's conversation, as admitted (ADR 0020 §2): {id, history}. Data, not
    # trust: what people typed and models wrote before, a fixed snapshot for this run.
    conversation: dict[str, Any] | None = None
    # The verified agent package the run executes, by digest (ADR 0010 §1, #115): its
    # spec is the run's, and its pieces run in the run's sandbox. None for runs started
    # from a spec directly (development).
    package: str | None = None

    @property
    def tenant_id(self) -> str | None:
        return None if self.context is None else self.context["tenant_id"]

    @property
    def principal_id(self) -> str | None:
        return None if self.context is None else self.context["principal_id"]

    def binding(self, connector: str) -> str | None:
        """The connection bound to a spec connector for this run, from trusted context."""
        bindings = None if self.context is None else self.context.get("connections")
        return None if not bindings else bindings.get(connector)

    @property
    def caller_actions(self) -> frozenset[str] | None:
        """The connector actions the caller holds, or None if not restricted (#24)."""
        actions = None if self.context is None else self.context.get("connector_actions")
        return None if actions is None else frozenset(actions)

    @property
    def files(self) -> tuple[str, ...] | None:
        """The files its input named (ADR 0019 §4): from its trusted context."""
        found = (self.context or {}).get("files")
        return tuple(found) if found else None

    @property
    def pending(self) -> list[dict[str, Any]]:
        """Approvals and waits this run is paused on."""
        return [
            {"instance": key, **{k: v for k, v in entry.items() if k != "status"}}
            for key, entry in self.journal.items()
            if entry.get("status") == "waiting"
        ]

    def usage(self, prefix: str = "") -> dict[str, float]:
        """Credits, tokens and connector calls recorded under an instance prefix."""
        total = {"cost_credits": 0.0, "tokens": 0.0, "connector_calls": 0.0}
        for key, entry in self.journal.items():
            if key.startswith(prefix):
                for k in total:
                    total[k] += entry.get(k, 0)
        return total

    def reserved(self, prefix: str = "") -> dict[str, float]:
        """Budget held by calls in flight under an instance prefix."""
        total = {"cost_credits": 0.0, "tokens": 0.0, "connector_calls": 0.0}
        for key, held in self.reservations.items():
            if key.startswith(prefix):
                for k in total:
                    total[k] += held.get(k, 0)
        return total

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> ExecutionRecord:
        data = json.loads(text)
        data["status"] = RunStatus(data["status"])
        return cls(**data)
