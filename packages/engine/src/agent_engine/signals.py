"""Rules for approvals, signals, cancellation and reconciliation.

These functions check a request against the run record and, if it is valid,
apply it to the record. They are shared by every runtime, so a signal is
accepted or rejected for exactly the same reasons in memory and on Temporal.
"""

from __future__ import annotations

import secrets
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError

from agent_spec import AgentSpec, CanonicalError
from agent_spec.nodes import WaitNode

from .errors import SignalRejected
from .interpreter import error_dict, find_node, record_event
from .state import ExecutionRecord, FailureReason, RunStatus


def pending_entry(record: ExecutionRecord, instance: str, kind: str, token: str) -> dict[str, Any]:
    """The waiting journal entry for `instance`, if `token` matches. Raises SignalRejected."""
    if record.status.terminal:
        raise SignalRejected(f"the run is {record.status.value}")
    entry = record.journal.get(instance)
    if not entry or entry.get("status") != "waiting" or entry.get("kind") != kind:
        raise SignalRejected(f"no pending {kind} at '{instance}' (stale or duplicate signal?)")
    if not secrets.compare_digest(str(token), str(entry["token"])):
        raise SignalRejected("invalid token")
    return entry


def apply_approval(
    record: ExecutionRecord,
    instance: str,
    now: float,
    *,
    token: str,
    decision: str,
    approver: str,
    role: str,
    payload_hash: str,
) -> None:
    entry = pending_entry(record, instance, "approval", token)
    if decision not in ("approved", "rejected"):
        raise SignalRejected("decision must be 'approved' or 'rejected'")
    if role not in entry["approver_roles"]:
        raise SignalRejected(f"role '{role}' may not decide this approval")
    if payload_hash != entry["payload_hash"]:
        raise SignalRejected("the payload hash does not match the action awaiting approval")
    if now >= entry["expires_at"]:
        raise SignalRejected("this approval has expired")
    record.journal[instance] = {
        "status": "succeeded",
        "output": {"decision": decision, "approver": approver},
        "approved_payload_hash": entry["payload_hash"],
    }
    record_event(record, now, instance, f"approval_{decision}")


def apply_signal(
    spec: AgentSpec,
    record: ExecutionRecord,
    instance: str,
    now: float,
    *,
    token: str,
    signal: str,
    payload: dict[str, Any] | None,
) -> None:
    entry = pending_entry(record, instance, "wait", token)
    if signal != entry["signal"]:
        raise SignalRejected(f"this wait expects signal '{entry['signal']}', not '{signal}'")
    if now >= entry["deadline_at"]:
        raise SignalRejected("the wait's deadline has passed")
    node = find_node(spec, entry["node_id"])
    payload = payload or {}
    if isinstance(node, WaitNode) and node.output_schema is not None:
        try:
            Draft202012Validator(node.output_schema).validate(payload)
        except JsonValidationError as exc:
            raise SignalRejected(f"signal payload is not valid: {exc.message}") from None
    record.journal[instance] = {"status": "succeeded", "output": payload}
    record_event(record, now, instance, "signal_received")


def apply_cancel(record: ExecutionRecord, now: float) -> bool:
    """Cancel a run. Returns False if it had already finished."""
    if record.status.terminal:
        return False
    record.status = RunStatus.CANCELLED
    record.error = {
        **error_dict(CanonicalError.EXECUTION_CANCELLED, "the run was cancelled", False, 0),
        "reason": FailureReason.CANCELLED.value,
    }
    record_event(record, now, "", "cancelled")
    return True


def apply_reconcile(
    record: ExecutionRecord,
    instance: str,
    now: float,
    *,
    succeeded: bool,
    output: Any,
    error_code: CanonicalError,
) -> None:
    entry = record.journal.get(instance)
    if record.status is not RunStatus.NEEDS_RECONCILIATION or not entry:
        raise SignalRejected("nothing to reconcile for this instance")
    if entry.get("status") != "dispatched":
        raise SignalRejected("this instance is not awaiting reconciliation")
    attempts = entry.get("attempt", 1)
    if succeeded:
        record.journal[instance] = {"status": "succeeded", "output": output, "attempts": attempts}
    else:
        record.journal[instance] = {
            "status": "failed",
            "error": error_dict(error_code, "failed (reconciled by an operator)", False, attempts),
            "reason": FailureReason.NON_RETRYABLE.value,
        }
    record.status = RunStatus.RUNNING
    record.error = None
    record_event(record, now, instance, "reconciled")
