"""The in-memory engine (technical guide §9, issues #12 and #53).

`Engine` is the execution interface: start, get, resume, approve, signal,
cancel and reconcile. It drives runs with the shared `Interpreter` on an
`InMemoryRuntime`:

* executors are called directly;
* the record is checkpointed to a `CheckpointStore` after every node;
* an approval or wait suspends the run (`Suspend`), and the next drive
  (after a signal, a resume or a restart) replays the journal and continues.

The Temporal worker (#54) implements the same interface on a Temporal runtime.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError

from agent_spec import AgentSpec, CanonicalError
from agent_spec.catalog import Catalog
from agent_spec.validation import validate

from . import signals
from .clock import Clock, SystemClock
from .context import RunContext
from .errors import ExecutionNotFound, InputNotValid, NodeError, SpecNotValid
from .executors import (
    ConnectorCall,
    ConnectorExecutor,
    EmitExecutor,
    ModelCall,
    ModelExecutor,
    StepResult,
)
from .interpreter import (
    Interpreter,
    RunTimedOut,
    Suspend,
    Uncertain,
    error_dict,
    record_event,
)
from .runtime import Call
from .state import ExecutionRecord, FailureReason, RunStatus
from .store import CheckpointStore, InMemoryStore


def _run_coroutine(coro: Any) -> None:
    """Run the interpreter to completion, whether or not the caller has an event loop.

    `Engine` is synchronous. From async code (a FastAPI handler, a test), run the
    walk on a helper thread with its own loop instead of nesting `asyncio.run`.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, coro).result()


class InMemoryRuntime:
    """Runs executors in-process and suspends runs instead of waiting."""

    def __init__(
        self,
        *,
        models: ModelExecutor | None,
        connectors: ConnectorExecutor | None,
        emitter: EmitExecutor | None,
        store: CheckpointStore,
        clock: Clock,
        new_token: Callable[[], str],
        estimate_cost: Callable[[Call], float] | None = None,
    ) -> None:
        self.models = models
        self.connectors = connectors
        self.emitter = emitter
        self.store = store
        self.clock = clock
        self._new_token = new_token
        self._estimate_cost = estimate_cost

    def now(self) -> float:
        return self.clock.now()

    def new_token(self) -> str:
        return self._new_token()

    def concurrent(self) -> bool:
        # Without real waiting there's nothing to overlap; one at a time keeps
        # fail_fast and any_success exact.
        return False

    def estimate_cost(self, call: Call) -> float:
        return self._estimate_cost(call) if self._estimate_cost else 0.0

    def checkpoint(self, record: ExecutionRecord) -> None:
        self.store.save(record)

    async def execute(self, call: Call) -> StepResult:
        if isinstance(call, ModelCall):
            if self.models is None:
                raise NodeError(CanonicalError.MODEL_PROVIDER_ERROR, "no model executor configured")
            return self.models.run(call)
        if isinstance(call, ConnectorCall):
            if self.connectors is None:
                raise NodeError(CanonicalError.CONNECTOR_ERROR, "no connector executor configured")
            return self.connectors.run(call)
        if self.emitter is None:
            raise NodeError(CanonicalError.INTERNAL_ERROR, "no emit executor configured")
        return self.emitter.run(call)

    async def sleep(self, seconds: float) -> None:
        self.clock.sleep(seconds)

    async def wait_for(self, record: ExecutionRecord, instance: str, deadline_at: float) -> bool:
        if self.clock.now() >= deadline_at:
            return False
        raise Suspend


class Engine:
    """Runs one agent spec version in memory.

    The public methods form the execution interface that the Temporal worker
    implements too: start, get, resume, approve, signal, cancel and reconcile.
    """

    def __init__(
        self,
        spec: AgentSpec,
        *,
        models: ModelExecutor | None = None,
        connectors: ConnectorExecutor | None = None,
        emitter: EmitExecutor | None = None,
        store: CheckpointStore | None = None,
        clock: Clock | None = None,
        new_id: Callable[[], str] | None = None,
        new_token: Callable[[], str] | None = None,
        estimate_cost: Callable[[Call], float] | None = None,
        context: RunContext | None = None,
        catalog: Catalog | None = None,
    ) -> None:
        """`context` is the trusted envelope (#76): every run this engine starts belongs
        to its tenant and principal, and runs of any other tenant are invisible to it.
        `catalog` is the connector catalog the spec is checked against (ADR 0009);
        production engines always pass it.
        """
        report = validate(spec, catalog)
        if not report.ok:
            details = "; ".join(str(i) for i in report.errors[:5])
            raise SpecNotValid(f"spec {spec.id}@{spec.version} is not valid: {details}")
        self.spec = spec
        self.context = context
        self.store: CheckpointStore = store if store is not None else InMemoryStore()
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._new_id = new_id or (lambda: f"exec_{uuid.uuid4().hex}")
        self.runtime = InMemoryRuntime(
            models=models,
            connectors=connectors,
            emitter=emitter,
            store=self.store,
            clock=self.clock,
            new_token=new_token or (lambda: secrets.token_urlsafe(32)),
            estimate_cost=estimate_cost,
        )
        self._input_validator = Draft202012Validator(spec.contract.input)
        self._output_validator = Draft202012Validator(spec.contract.output)

    # ------------------------------------------------------------ public API

    def start(
        self,
        input: dict[str, Any],
        idempotency_key: str | None = None,
        *,
        conversation: dict[str, Any] | None = None,  # a chat agent's (ADR 0020 §2)
    ) -> ExecutionRecord:
        """Admit and run an execution. A repeated idempotency key returns the same run."""
        if idempotency_key is not None:
            existing = self.store.find_by_idempotency_key(idempotency_key, self._tenant)
            if existing is not None:
                return self.get(existing)
        try:
            self._input_validator.validate(input)
        except JsonValidationError as exc:
            raise InputNotValid(f"input does not match contract.input: {exc.message}") from None
        now = self.clock.now()
        record = ExecutionRecord(
            execution_id=self._new_id(),
            agent_id=self.spec.id,
            agent_version=self.spec.version,
            idempotency_key=idempotency_key,
            input=json.loads(json.dumps(input)),
            started_at=now,
            conversation=None if conversation is None else json.loads(json.dumps(conversation)),
            deadline_at=now + self.spec.limits.max_duration_seconds,
            context=self.context.as_dict() if self.context else None,
        )
        record_event(record, now, "", "admitted")
        self.store.save(record)
        return self._drive(record)

    def get(self, execution_id: str) -> ExecutionRecord:
        record = self.store.load(execution_id)
        # Another tenant's run looks exactly like a missing one.
        if record is None or record.tenant_id != self._tenant:
            raise ExecutionNotFound(execution_id)
        return record

    @property
    def _tenant(self) -> str | None:
        return None if self.context is None else self.context.tenant_id

    def resume(self, execution_id: str) -> ExecutionRecord:
        """Continue a run from its last checkpoint (after a crash, or to process timeouts)."""
        return self._drive(self.get(execution_id))

    def approve(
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
        """Record a human decision for one pending approval, then continue the run."""
        record = self.get(execution_id)
        signals.apply_approval(
            record,
            instance,
            self.clock.now(),
            token=token,
            decision=decision,
            approver=approver,
            role=role,
            payload_hash=payload_hash,
        )
        self.store.save(record)
        return self._drive(record)

    def signal(
        self,
        execution_id: str,
        instance: str,
        *,
        token: str,
        signal: str,
        payload: dict[str, Any] | None = None,
    ) -> ExecutionRecord:
        """Deliver a named signal to one pending wait, then continue the run."""
        record = self.get(execution_id)
        signals.apply_signal(
            self.spec,
            record,
            instance,
            self.clock.now(),
            token=token,
            signal=signal,
            payload=payload,
        )
        self.store.save(record)
        return self._drive(record)

    def cancel(self, execution_id: str) -> ExecutionRecord:
        record = self.get(execution_id)
        if signals.apply_cancel(record, self.clock.now()):
            self.store.save(record)
        return record

    def reconcile(
        self,
        execution_id: str,
        instance: str,
        *,
        succeeded: bool,
        output: Any = None,
        error_code: CanonicalError = CanonicalError.CONNECTOR_ERROR,
    ) -> ExecutionRecord:
        """Resolve an uncertain side effect after checking with the provider (§10)."""
        record = self.get(execution_id)
        signals.apply_reconcile(
            record,
            instance,
            self.clock.now(),
            succeeded=succeeded,
            output=output,
            error_code=error_code,
        )
        self.store.save(record)
        return self._drive(record)

    # ------------------------------------------------------------- the driver

    def _drive(self, record: ExecutionRecord) -> ExecutionRecord:
        if record.status.terminal or record.status is RunStatus.NEEDS_RECONCILIATION:
            return record
        record.status = RunStatus.RUNNING
        interpreter = Interpreter(self.spec, record, self.runtime, self._output_validator)
        now = self.clock.now
        try:
            _run_coroutine(interpreter.run())
        except Suspend:
            record.status = RunStatus.WAITING
            record_event(record, now(), "", "waiting")
        except Uncertain as exc:
            record.status = RunStatus.NEEDS_RECONCILIATION
            record.error = error_dict(
                CanonicalError.CONNECTOR_ERROR,
                f"the outcome of '{exc.instance}' is unknown; reconcile it before continuing",
                False,
                0,
            )
            record_event(record, now(), exc.instance, "needs_reconciliation")
        except RunTimedOut:
            record.status = RunStatus.FAILED
            record.error = {
                **error_dict(
                    CanonicalError.EXECUTION_TIMED_OUT,
                    "the run passed limits.max_duration_seconds",
                    False,
                    0,
                ),
                "reason": FailureReason.TIMEOUT.value,
            }
            record_event(record, now(), "", "timed_out")
        self.store.save(record)
        return record
