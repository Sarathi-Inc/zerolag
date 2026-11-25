"""What a run read needs, kept in the database (#239).

The gateway used to read a run's live state with a Temporal query, which only a running
worker answers, so run workers could never scale to zero (ADR 0017 amendment). Now the
run workflow saves a compact read model whenever it changes (an activity, which survives
the workflow leaving a worker's cache), and the gateway answers reads from it.

The model is what reads, results and approvals need: status, output, error, the waiting
approvals and waits (with their tokens, which the gateway holds), usage and times. It's
encoded with the platform's data converter in the run's own workflow context, so it's
encrypted with the run's key and, if large, offloaded to the tenant's object storage,
exactly as the run's payloads in Temporal are. The database never holds it in clear.

`seq` orders the saves: the gateway writes 1 when it admits a run; the workflow counts
from 2. A save never replaces a later one.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from agent_engine.state import ExecutionRecord, RunStatus

STATE_PATCH = "run-state-v1"
FIRST_SEQ = 1  # the gateway's, at admission


@dataclass
class RunState:
    """One save of a run's read model, for the agent.run_state activity."""

    tenant_id: str
    execution_id: str
    seq: int
    state: dict[str, Any]


def read_model(record: ExecutionRecord) -> dict[str, Any]:
    """The part of a run a read needs. A fresh copy: the record keeps changing."""
    return copy.deepcopy(
        {
            "execution_id": record.execution_id,
            "agent_id": record.agent_id,
            "agent_version": record.agent_version,
            "principal_id": record.principal_id,
            "status": record.status.value,
            "output": record.output,
            "error": record.error,
            "started_at": record.started_at,
            "deadline_at": record.deadline_at,
            "pending": record.pending,
            "usage": record.usage(),
        }
    )


def admitted_model(
    *,
    execution_id: str,
    agent_id: str,
    agent_version: str,
    principal_id: str,
    started_at: float,
    deadline_at: float,
) -> dict[str, Any]:
    """A run the gateway has admitted and no worker has picked up yet: running, as far as
    anyone reading it can tell, with nothing done."""
    return {
        "execution_id": execution_id,
        "agent_id": agent_id,
        "agent_version": agent_version,
        "principal_id": principal_id,
        "status": RunStatus.RUNNING.value,
        "output": None,
        "error": None,
        "started_at": started_at,
        "deadline_at": deadline_at,
        "pending": [],
        "usage": {"cost_credits": 0.0, "tokens": 0.0, "connector_calls": 0.0},
    }


class StoredRun:
    """A run as last saved: read like the record a query returns (status, pending,
    usage(), output, error, ids and times)."""

    def __init__(self, model: dict[str, Any]) -> None:
        self.model = model
        self.execution_id: str = model["execution_id"]
        self.agent_id: str = model["agent_id"]
        self.agent_version: str = model["agent_version"]
        self.principal_id: str | None = model.get("principal_id")
        self.status = RunStatus(model["status"])
        self.output: dict[str, Any] | None = model.get("output")
        self.error: dict[str, Any] | None = model.get("error")
        self.started_at: float = model["started_at"]
        self.deadline_at: float = model["deadline_at"]
        self.pending: list[dict[str, Any]] = list(model.get("pending") or [])

    def usage(self) -> dict[str, float]:
        return dict(self.model.get("usage") or {})


def _converter(converter: Any, namespace: str, execution_id: str) -> Any:
    from temporalio.converter import WorkflowSerializationContext

    return converter.with_context(
        WorkflowSerializationContext(namespace=namespace, workflow_id=execution_id)
    )


async def encode_state(
    converter: Any, namespace: str, execution_id: str, model: dict[str, Any]
) -> bytes:
    """The model as the run's payloads are: encrypted with its tenant's key."""
    [payload] = await _converter(converter, namespace, execution_id).encode([model])
    return payload.SerializeToString()


async def decode_state(converter: Any, namespace: str, execution_id: str, data: bytes) -> StoredRun:
    from temporalio.api.common.v1 import Payload

    [model] = await _converter(converter, namespace, execution_id).decode(
        [Payload.FromString(data)], [dict]
    )
    return StoredRun(model)
