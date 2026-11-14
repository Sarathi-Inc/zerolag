"""`TemporalEngine`: the execution interface, backed by Temporal.

It mirrors `agent_engine.Engine` (start, get, approve, signal, cancel,
reconcile), but every method is async and runs go to a Temporal cluster.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError
from temporalio.client import (
    Client,
    WorkflowFailureError,
    WorkflowHandle,
    WorkflowUpdateFailedError,
)
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from agent_engine import ExecutionRecord, RunStatus
from agent_engine.errors import InputNotValid, SignalRejected, SpecNotValid
from agent_spec import AgentSpec, CanonicalError
from agent_spec.validation import validate

from .workflow import (
    AgentRunWorkflow,
    ApproveRequest,
    ReconcileRequest,
    RunInput,
    SignalRequest,
)

DEFAULT_TASK_QUEUE = "agents-standard"  # one queue per runtime class (ADR 0005)


def _record(data: dict[str, Any] | None) -> ExecutionRecord | None:
    return ExecutionRecord.from_json(json.dumps(data)) if data is not None else None


class TemporalEngine:
    def __init__(
        self,
        client: Client,
        spec: AgentSpec,
        *,
        task_queue: str = DEFAULT_TASK_QUEUE,
        new_id: Callable[[], str] | None = None,
    ) -> None:
        report = validate(spec)
        if not report.ok:
            details = "; ".join(str(i) for i in report.errors[:5])
            raise SpecNotValid(f"spec {spec.id}@{spec.version} is not valid: {details}")
        self.client = client
        self.spec = spec
        self.task_queue = task_queue
        self._new_id = new_id or (lambda: f"exec_{uuid.uuid4().hex}")
        self._spec_doc = json.loads(spec.model_dump_json(exclude_none=True))
        self._input_validator = Draft202012Validator(spec.contract.input)

    def execution_id_for(self, idempotency_key: str) -> str:
        """A stable execution ID per agent version and idempotency key (#14)."""
        digest = hashlib.sha256(
            f"{self.spec.id}@{self.spec.version}:{idempotency_key}".encode()
        ).hexdigest()
        return f"exec_{digest[:32]}"

    # --- the interface --------------------------------------------------------------

    async def start(
        self, input: dict[str, Any], idempotency_key: str | None = None
    ) -> ExecutionRecord:
        """Admit a run and return its record once it settles (waiting, finished, or stuck)."""
        try:
            self._input_validator.validate(input)
        except JsonValidationError as exc:
            raise InputNotValid(f"input does not match contract.input: {exc.message}") from None
        execution_id = self.execution_id_for(idempotency_key) if idempotency_key else self._new_id()
        # If the run already finished, its ID can't be reused: return the existing run.
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await self.client.start_workflow(
                AgentRunWorkflow.run,
                RunInput(self._spec_doc, input, execution_id, idempotency_key),
                id=execution_id,
                task_queue=self.task_queue,
                # A duplicate admission joins the existing run instead of starting another.
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        return await self.settled(execution_id)

    async def get(self, execution_id: str) -> ExecutionRecord:
        record = _record(await self._handle(execution_id).query(AgentRunWorkflow.get_record))
        if record is None:
            raise SignalRejected(f"run {execution_id} has not started yet")
        return record

    async def approve(
        self,
        execution_id: str,
        instance: str,
        *,
        token: str,
        decision: str,
        approver: str,
        role: str,
        payload_hash: str,
    ) -> ExecutionRecord:
        req = ApproveRequest(instance, token, decision, approver, role, payload_hash)
        await self._update(execution_id, AgentRunWorkflow.approve, req)
        return await self.settled(execution_id)

    async def signal(
        self,
        execution_id: str,
        instance: str,
        *,
        token: str,
        signal: str,
        payload: dict[str, Any] | None = None,
    ) -> ExecutionRecord:
        req = SignalRequest(instance, token, signal, payload or {})
        await self._update(execution_id, AgentRunWorkflow.deliver_signal, req)
        return await self.settled(execution_id)

    async def reconcile(
        self,
        execution_id: str,
        instance: str,
        *,
        succeeded: bool,
        output: Any = None,
        error_code: CanonicalError = CanonicalError.CONNECTOR_ERROR,
    ) -> ExecutionRecord:
        req = ReconcileRequest(instance, succeeded, output, error_code.value)
        await self._update(execution_id, AgentRunWorkflow.reconcile, req)
        return await self.settled(execution_id)

    async def cancel(self, execution_id: str) -> ExecutionRecord:
        handle = self._handle(execution_id)
        record = await self.get(execution_id)
        if record.status.terminal:
            return record
        await handle.cancel()
        try:
            return _record(await handle.result())  # type: ignore[return-value]
        except WorkflowFailureError:
            return await self.get(execution_id)

    # --- helpers --------------------------------------------------------------------

    async def settled(self, execution_id: str, timeout: float = 15.0) -> ExecutionRecord:
        """Poll until the run is no longer actively running."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                record = await self.get(execution_id)
                if record.status is not RunStatus.RUNNING:
                    return record
            except SignalRejected:
                pass  # not started yet
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {execution_id} did not settle within {timeout}s")
            await asyncio.sleep(0.05)

    def _handle(self, execution_id: str) -> WorkflowHandle[Any, Any]:
        return self.client.get_workflow_handle(execution_id)

    async def _update(self, execution_id: str, update: Any, req: Any) -> None:
        try:
            await self._handle(execution_id).execute_update(update, req)
        except WorkflowUpdateFailedError as exc:
            message = getattr(exc.cause, "message", None) or str(exc.cause or exc)
            raise SignalRejected(message) from None
        except RPCError as exc:
            # A finished workflow accepts no updates; report it like the in-memory engine.
            record = await self.get(execution_id)
            if record.status.terminal:
                raise SignalRejected(f"the run is {record.status.value}") from None
            raise exc
