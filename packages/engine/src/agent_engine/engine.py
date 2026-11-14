"""The in-memory engine (technical guide §9, issue #12).

How it works:

* A run is driven by walking the workflow graph from `start`.
* Every node *instance* writes its result to the run's journal, and the record
  is checkpointed after each node and before any external side effect.
* Resuming (after a pause, a signal or a crash) walks the graph again from the
  start. Journaled nodes return their recorded result without running, so work
  continues exactly where it stopped. This is the same replay model Temporal
  uses, which is what lets phase 2 move the engine there without a rewrite.
* Branches of a `parallel` node and items of a `foreach` run one after another,
  in declared order. Concurrency is a phase 2 concern; the join, failure and
  budget semantics are already the real ones.
"""

from __future__ import annotations

import hashlib
import json
import random
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError

from agent_spec import AgentSpec, CanonicalError
from agent_spec.nodes import (
    ApprovalNode,
    ConditionNode,
    ConnectorNode,
    EmitNode,
    EndNode,
    FailurePolicy,
    ForeachNode,
    JoinPolicy,
    ModelNode,
    ParallelNode,
    Scope,
    StartNode,
    TransformNode,
    WaitNode,
)
from agent_spec.validation import validate

from .cel_eval import CelEvalError, evaluate
from .clock import Clock, SystemClock
from .errors import (
    ExecutionNotFound,
    InputNotValid,
    NodeError,
    SignalRejected,
    SpecNotValid,
)
from .executors import (
    ConnectorCall,
    ConnectorExecutor,
    EmitCall,
    EmitExecutor,
    ModelCall,
    ModelExecutor,
    StepResult,
)
from .state import ExecutionRecord, FailureReason, RunStatus
from .store import CheckpointStore, InMemoryStore
from .values import Absent, Frame, RunContext, resolve, resolve_mapping

AnyNode = Any


class _Suspend(Exception):
    """The run is paused on an approval or wait."""


class _Uncertain(Exception):
    """A side effect was dispatched but its outcome was never recorded."""

    def __init__(self, instance: str) -> None:
        self.instance = instance


class _RunTimedOut(Exception):
    pass


@dataclass
class _Outcome:
    ok: bool
    output: Any = None
    error: dict[str, Any] | None = None
    next: str | None = None  # explicit successor (condition, approval)


@dataclass
class _ScopeResult:
    ok: bool
    last: str
    error: dict[str, Any] | None = None


def payload_hash(payload: Any) -> str:
    """Canonical SHA-256 of a JSON payload; binds an approval to an exact action (§10)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _error(code: CanonicalError, message: str, retryable: bool, attempts: int) -> dict[str, Any]:
    return {"code": code.value, "message": message, "retryable": retryable, "attempts": attempts}


class Engine:
    """Runs one agent spec version.

    The public methods form the execution interface that phase 2 implements on
    Temporal: start, get, resume, approve, signal, cancel and reconcile.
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
    ) -> None:
        report = validate(spec)
        if not report.ok:
            details = "; ".join(str(i) for i in report.errors[:5])
            raise SpecNotValid(f"spec {spec.id}@{spec.version} is not valid: {details}")
        self.spec = spec
        self.models = models
        self.connectors = connectors
        self.emitter = emitter
        self.store: CheckpointStore = store if store is not None else InMemoryStore()
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._new_id = new_id or (lambda: f"exec_{uuid.uuid4().hex}")
        self._new_token = new_token or (lambda: secrets.token_urlsafe(32))
        self._input_validator = Draft202012Validator(spec.contract.input)
        self._output_validator = Draft202012Validator(spec.contract.output)

    # ------------------------------------------------------------ public API

    def start(self, input: dict[str, Any], idempotency_key: str | None = None) -> ExecutionRecord:
        """Admit and run an execution. A repeated idempotency key returns the same run."""
        if idempotency_key is not None:
            existing = self.store.find_by_idempotency_key(idempotency_key)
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
            deadline_at=now + self.spec.limits.max_duration_seconds,
        )
        self._event(record, "", "admitted")
        self.store.save(record)
        return self._drive(record)

    def get(self, execution_id: str) -> ExecutionRecord:
        record = self.store.load(execution_id)
        if record is None:
            raise ExecutionNotFound(execution_id)
        return record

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
        entry = self._pending(record, instance, "approval", token)
        if decision not in ("approved", "rejected"):
            raise SignalRejected("decision must be 'approved' or 'rejected'")
        if role not in entry["approver_roles"]:
            raise SignalRejected(f"role '{role}' may not decide this approval")
        if payload_hash != entry["payload_hash"]:
            raise SignalRejected("the payload hash does not match the action awaiting approval")
        if self.clock.now() >= entry["expires_at"]:
            raise SignalRejected("this approval has expired")
        record.journal[instance] = {
            "status": "succeeded",
            "output": {"decision": decision, "approver": approver},
            "approved_payload_hash": entry["payload_hash"],
        }
        self._event(record, instance, f"approval_{decision}")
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
        entry = self._pending(record, instance, "wait", token)
        if signal != entry["signal"]:
            raise SignalRejected(f"this wait expects signal '{entry['signal']}', not '{signal}'")
        if self.clock.now() >= entry["deadline_at"]:
            raise SignalRejected("the wait's deadline has passed")
        node = self._node_by_id(entry["node_id"])
        payload = payload or {}
        if isinstance(node, WaitNode) and node.output_schema is not None:
            try:
                Draft202012Validator(node.output_schema).validate(payload)
            except JsonValidationError as exc:
                raise SignalRejected(f"signal payload is not valid: {exc.message}") from None
        record.journal[instance] = {"status": "succeeded", "output": payload}
        self._event(record, instance, "signal_received")
        self.store.save(record)
        return self._drive(record)

    def cancel(self, execution_id: str) -> ExecutionRecord:
        record = self.get(execution_id)
        if record.status.terminal:
            return record
        record.status = RunStatus.CANCELLED
        record.error = {
            **_error(CanonicalError.EXECUTION_CANCELLED, "the run was cancelled", False, 0),
            "reason": FailureReason.CANCELLED.value,
        }
        self._event(record, "", "cancelled")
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
        entry = record.journal.get(instance)
        if record.status is not RunStatus.NEEDS_RECONCILIATION or not entry:
            raise SignalRejected("nothing to reconcile for this instance")
        if entry.get("status") != "dispatched":
            raise SignalRejected("this instance is not awaiting reconciliation")
        attempts = entry.get("attempt", 1)
        if succeeded:
            record.journal[instance] = {
                "status": "succeeded",
                "output": output,
                "attempts": attempts,
            }
        else:
            record.journal[instance] = {
                "status": "failed",
                "error": _error(error_code, "failed (reconciled by an operator)", False, attempts),
                "reason": FailureReason.NON_RETRYABLE.value,
            }
        record.status = RunStatus.RUNNING
        record.error = None
        self._event(record, instance, "reconciled")
        self.store.save(record)
        return self._drive(record)

    # ------------------------------------------------------------- the driver

    def _drive(self, record: ExecutionRecord) -> ExecutionRecord:
        if record.status.terminal or record.status is RunStatus.NEEDS_RECONCILIATION:
            return record
        record.status = RunStatus.RUNNING
        run = _Run(self, record)
        try:
            run.check_deadline()
            start = next(n for n in self.spec.workflow.nodes if isinstance(n, StartNode))
            nodes = {n.id: n for n in self.spec.workflow.nodes}
            run.top_level(nodes, start.id)
        except _Suspend:
            record.status = RunStatus.WAITING
            self._event(record, "", "waiting")
        except _Uncertain as exc:
            record.status = RunStatus.NEEDS_RECONCILIATION
            record.error = _error(
                CanonicalError.CONNECTOR_ERROR,
                f"the outcome of '{exc.instance}' is unknown; reconcile it before continuing",
                False,
                0,
            )
            self._event(record, exc.instance, "needs_reconciliation")
        except _RunTimedOut:
            record.status = RunStatus.FAILED
            record.error = {
                **_error(
                    CanonicalError.EXECUTION_TIMED_OUT,
                    "the run passed limits.max_duration_seconds",
                    False,
                    0,
                ),
                "reason": FailureReason.TIMEOUT.value,
            }
            self._event(record, "", "timed_out")
        self.store.save(record)
        return record

    # ---------------------------------------------------------------- helpers

    def _pending(self, record: ExecutionRecord, instance: str, kind: str, token: str) -> dict:
        if record.status.terminal:
            raise SignalRejected(f"the run is {record.status.value}")
        entry = record.journal.get(instance)
        if not entry or entry.get("status") != "waiting" or entry.get("kind") != kind:
            raise SignalRejected(f"no pending {kind} at '{instance}' (stale or duplicate signal?)")
        if not secrets.compare_digest(str(token), str(entry["token"])):
            raise SignalRejected("invalid token")
        return entry

    def _node_by_id(self, node_id: str) -> AnyNode:
        def search(nodes: tuple[AnyNode, ...]) -> AnyNode | None:
            for n in nodes:
                if n.id == node_id:
                    return n
                scopes: list[Scope] = []
                if isinstance(n, ParallelNode):
                    scopes = list(n.branches)
                elif isinstance(n, ForeachNode):
                    scopes = [n.body]
                for s in scopes:
                    if (found := search(s.nodes)) is not None:
                        return found
            return None

        return search(self.spec.workflow.nodes)

    def _event(self, record: ExecutionRecord, instance: str, event: str, **extra: Any) -> None:
        record.trace.append({"at": self.clock.now(), "instance": instance, "event": event, **extra})


class _Run:
    """One drive of one execution: walks the graph, replaying the journal."""

    def __init__(self, engine: Engine, record: ExecutionRecord) -> None:
        self.engine = engine
        self.spec = engine.spec
        self.record = record
        self.ctx = RunContext(
            input=record.input,
            run={
                "execution_id": record.execution_id,
                "agent_id": record.agent_id,
                "agent_version": record.agent_version,
            },
        )

    # --- bookkeeping -------------------------------------------------------

    @property
    def journal(self) -> dict[str, dict[str, Any]]:
        return self.record.journal

    def save(self) -> None:
        self.engine.store.save(self.record)

    def event(self, instance: str, event: str, **extra: Any) -> None:
        self.engine._event(self.record, instance, event, **extra)

    def now(self) -> float:
        return self.engine.clock.now()

    def check_deadline(self) -> None:
        if self.now() > self.record.deadline_at:
            raise _RunTimedOut

    # --- walking -----------------------------------------------------------

    def top_level(self, nodes: dict[str, AnyNode], entry: str) -> None:
        frame = Frame(prefix="")
        current: str | None = entry
        while current is not None:
            node = nodes[current]
            if isinstance(node, EndNode):
                self.finish(node, frame)
                return
            outcome = self.node(node, frame)
            nxt = self.successor(node, outcome)
            if nxt is None:  # failure with no handler (success edges are required here)
                self.fail_run(current, outcome.error)
                return
            current = nxt

    def scope(self, scope: Scope, frame: Frame) -> _ScopeResult:
        nodes = {n.id: n for n in scope.nodes}
        current = scope.entry
        while True:
            node = nodes[current]
            outcome = self.node(node, frame)
            nxt = self.successor(node, outcome)
            if nxt is None:
                return _ScopeResult(outcome.ok, current, None if outcome.ok else outcome.error)
            current = nxt

    def successor(self, node: AnyNode, outcome: _Outcome) -> str | None:
        if isinstance(node, ConditionNode):
            return outcome.next if outcome.ok else node.on_failure
        if isinstance(node, ApprovalNode):
            if not outcome.ok:
                return node.on_failure
            return node.on_success if outcome.output["decision"] == "approved" else node.on_rejected
        if isinstance(node, WaitNode):
            return node.on_success if outcome.ok else node.on_timeout
        if outcome.ok:
            return getattr(node, "on_success", None)
        return getattr(node, "on_failure", None)

    def finish(self, node: EndNode, frame: Frame) -> None:
        output = resolve_mapping(node.output, frame, self.ctx)
        try:
            self.engine._output_validator.validate(output)
        except JsonValidationError as exc:
            self.fail_run(
                node.id,
                _error(
                    CanonicalError.INTERNAL_ERROR,
                    f"output does not match contract.output: {exc.message}",
                    False,
                    1,
                ),
            )
            return
        self.record.output = output
        self.record.status = RunStatus.SUCCEEDED
        self.event(node.id, "succeeded")

    def fail_run(self, node_id: str, error: dict[str, Any] | None) -> None:
        self.record.status = RunStatus.FAILED
        entry = self.journal.get(node_id, {})
        self.record.error = {
            **(error or _error(CanonicalError.INTERNAL_ERROR, "failed", False, 0)),
            "node": node_id,
            "reason": entry.get("reason", FailureReason.NON_RETRYABLE.value),
        }
        self.event(node_id, "run_failed")

    # --- one node ----------------------------------------------------------

    def node(self, node: AnyNode, frame: Frame) -> _Outcome:
        key = frame.prefix + node.id
        entry = self.journal.get(key)
        if entry is not None and entry["status"] in ("succeeded", "failed"):
            outcome = self.replay(node, entry, frame)
            if outcome is not None:
                return outcome
        elif entry is not None and entry["status"] == "dispatched":
            raise _Uncertain(key)

        if entry is None or entry["status"] != "waiting":
            self.check_deadline()
        outcome = self.execute(node, key, frame)
        self.expose(node, outcome, frame)
        return outcome

    def replay(self, node: AnyNode, entry: dict[str, Any], frame: Frame) -> _Outcome | None:
        """Rebuild a journaled outcome. Returns None if the node must run again."""
        if entry["status"] == "failed":
            outcome = _Outcome(False, error=entry["error"])
        else:
            outcome = _Outcome(True, output=entry.get("output"), next=entry.get("next"))
            if isinstance(node, ApprovalNode):
                current = payload_hash(resolve_mapping(node.payload, frame, self.ctx))
                if current != entry.get("approved_payload_hash"):
                    outcome = _Outcome(
                        False,
                        error=_error(
                            CanonicalError.APPROVAL_REQUIRED,
                            "the payload changed after approval; a new approval is required",
                            False,
                            1,
                        ),
                    )
        self.expose(node, outcome, frame)
        return outcome

    def expose(self, node: AnyNode, outcome: _Outcome, frame: Frame) -> None:
        if not outcome.ok:
            frame.errors[node.id] = outcome.error or {}
        elif not isinstance(node, StartNode | EndNode | ConditionNode | EmitNode):
            frame.outputs[node.id] = outcome.output

    def execute(self, node: AnyNode, key: str, frame: Frame) -> _Outcome:
        if isinstance(node, StartNode):
            return _Outcome(True)
        if isinstance(node, ConditionNode):
            return self.condition(node, key, frame)
        if isinstance(node, TransformNode):
            return self.transform(node, key, frame)
        if isinstance(node, ModelNode | ConnectorNode | EmitNode):
            return self.call(node, key, frame)
        if isinstance(node, ParallelNode):
            return self.parallel(node, key, frame)
        if isinstance(node, ForeachNode):
            return self.foreach(node, key, frame)
        if isinstance(node, ApprovalNode):
            return self.approval(node, key, frame)
        if isinstance(node, WaitNode):
            return self.wait(node, key)
        raise AssertionError(f"unexpected node {node!r}")  # pragma: no cover

    def succeed(self, key: str, output: Any = None, **extra: Any) -> _Outcome:
        self.journal[key] = {"status": "succeeded", "output": output, **extra}
        self.event(key, "succeeded")
        self.save()
        return _Outcome(True, output=output, next=extra.get("next"))

    def failed(
        self,
        key: str,
        code: CanonicalError,
        message: str,
        *,
        reason: FailureReason = FailureReason.NON_RETRYABLE,
        retryable: bool = False,
        attempts: int = 1,
        **extra: Any,
    ) -> _Outcome:
        error = _error(code, message, retryable, attempts)
        self.journal[key] = {"status": "failed", "error": error, "reason": reason.value, **extra}
        self.event(key, "failed", code=code.value, reason=reason.value)
        self.save()
        return _Outcome(False, error=error)

    # --- node types --------------------------------------------------------

    def condition(self, node: ConditionNode, key: str, frame: Frame) -> _Outcome:
        env = {
            "input": self.ctx.input,
            "run": self.ctx.run,
            "nodes": frame.visible_nodes(),
            "each": frame.visible_each(),
        }
        for case in node.cases:
            try:
                if evaluate(case.when, env):
                    return self.succeed(key, next=case.next)
            except CelEvalError as exc:
                return self.failed(
                    key, CanonicalError.INVALID_INPUT, f"condition could not be evaluated: {exc}"
                )
        return self.succeed(key, next=node.default)

    def transform(self, node: TransformNode, key: str, frame: Frame) -> _Outcome:
        output = resolve_mapping(node.output, frame, self.ctx)
        try:
            Draft202012Validator(node.output_schema).validate(output)
        except JsonValidationError as exc:
            return self.failed(
                key,
                CanonicalError.INTERNAL_ERROR,
                f"output does not match output_schema: {exc.message}",
            )
        return self.succeed(key, output)

    def call(self, node: ModelNode | ConnectorNode | EmitNode, key: str, frame: Frame) -> _Outcome:
        """Run a model, connector or emit call with budgets, retries and journaling."""
        policy = self.spec.retry_policies.get(node.retry_policy) if node.retry_policy else None
        max_attempts = policy.max_attempts if policy else 1
        retryable_codes = set(policy.retryable_errors) if policy else set()
        side_effects = node.side_effects
        cost = 0.0
        tokens = 0
        calls = 0
        attempt = 0
        idempotency_key = f"{self.record.execution_id}:{key}"
        while True:
            attempt += 1
            try:
                self.check_budget(node, frame)
                if side_effects:
                    self.journal[key] = {"status": "dispatched", "attempt": attempt}
                    self.save()
                self.event(key, "started", attempt=attempt)
                started = self.now()
                result = self.dispatch(node, key, frame, attempt, idempotency_key)
                elapsed = self.now() - started
                cost += result.cost_credits
                tokens += result.tokens
                calls += 1 if isinstance(node, ConnectorNode) else 0
                timeout = node.timeout_seconds
                if timeout is not None and elapsed > timeout:
                    raise NodeError(
                        CanonicalError.EXECUTION_TIMED_OUT,
                        f"took {elapsed:.0f}s; timeout_seconds is {timeout}",
                    )
                self.check_output(node, result.output)
            except NodeError as err:
                can_retry = err.code in retryable_codes
                if can_retry and attempt < max_attempts:
                    delay = self.backoff(policy, key, attempt)  # type: ignore[arg-type]
                    self.event(key, "retrying", attempt=attempt, code=err.code.value, delay=delay)
                    self.engine.clock.sleep(delay)
                    continue
                if err.code is CanonicalError.EXECUTION_TIMED_OUT:
                    reason = FailureReason.TIMEOUT
                elif can_retry:
                    reason = FailureReason.RETRY_EXHAUSTED
                else:
                    reason = FailureReason.NON_RETRYABLE
                return self.failed(
                    key,
                    err.code,
                    err.message,
                    reason=reason,
                    retryable=can_retry,
                    attempts=attempt,
                    cost_credits=cost,
                    tokens=tokens,
                    connector_calls=calls,
                )
            return self.succeed(
                key,
                result.output,
                attempts=attempt,
                cost_credits=cost,
                tokens=tokens,
                connector_calls=calls,
            )

    def dispatch(
        self,
        node: ModelNode | ConnectorNode | EmitNode,
        key: str,
        frame: Frame,
        attempt: int,
        idempotency_key: str,
    ) -> StepResult:
        eid = self.record.execution_id
        if isinstance(node, ModelNode):
            if self.engine.models is None:
                raise NodeError(CanonicalError.MODEL_PROVIDER_ERROR, "no model executor configured")
            cfg = self.spec.models[node.model]
            return self.engine.models.run(
                ModelCall(
                    execution_id=eid,
                    node_id=node.id,
                    instance=key,
                    model=node.model,
                    provider=cfg.provider,
                    model_id=cfg.model_id,
                    instructions=node.instructions,
                    input=resolve_mapping(node.input, frame, self.ctx),
                    output_schema=node.output_schema,
                    max_output_tokens=node.max_output_tokens,
                    attempt=attempt,
                )
            )
        if isinstance(node, ConnectorNode):
            if self.engine.connectors is None:
                raise NodeError(CanonicalError.CONNECTOR_ERROR, "no connector executor configured")
            return self.engine.connectors.run(
                ConnectorCall(
                    execution_id=eid,
                    node_id=node.id,
                    instance=key,
                    connector=node.connector,
                    action=node.action,
                    input=resolve_mapping(node.input, frame, self.ctx),
                    idempotency_key=idempotency_key,
                    side_effects=node.side_effects,
                    attempt=attempt,
                )
            )
        if self.engine.emitter is None:
            raise NodeError(CanonicalError.INTERNAL_ERROR, "no emit executor configured")
        return self.engine.emitter.run(
            EmitCall(
                execution_id=eid,
                node_id=node.id,
                instance=key,
                destination=node.destination,
                payload=resolve_mapping(node.payload, frame, self.ctx),
                idempotency_key=idempotency_key,
                attempt=attempt,
            )
        )

    def check_output(self, node: AnyNode, output: Any) -> None:
        schema = getattr(node, "output_schema", None)
        if schema is None:
            return
        try:
            Draft202012Validator(schema).validate(output)
        except JsonValidationError as exc:
            code = (
                CanonicalError.MODEL_PROVIDER_ERROR
                if isinstance(node, ModelNode)
                else CanonicalError.CONNECTOR_ERROR
            )
            raise NodeError(code, f"output does not match output_schema: {exc.message}") from None

    def check_budget(self, node: AnyNode, frame: Frame) -> None:
        limits = self.spec.limits
        usage = self.record.usage()
        if usage["cost_credits"] >= limits.max_cost_credits:
            raise NodeError(CanonicalError.BUDGET_EXCEEDED, "limits.max_cost_credits is used up")
        if isinstance(node, ModelNode) and usage["tokens"] >= limits.max_model_tokens:
            raise NodeError(CanonicalError.LIMIT_REACHED, "limits.max_model_tokens is used up")
        if (
            isinstance(node, ConnectorNode)
            and usage["connector_calls"] >= limits.max_connector_calls
        ):
            raise NodeError(CanonicalError.LIMIT_REACHED, "limits.max_connector_calls is used up")
        for f in frame.chain():
            for foreach_id, prefix in f.foreach_prefixes.items():
                foreach = self.engine._node_by_id(foreach_id)
                spent = self.record.usage(prefix)
                if spent["cost_credits"] >= foreach.budget.max_cost_credits:
                    raise NodeError(
                        CanonicalError.BUDGET_EXCEEDED,
                        f"the budget of foreach '{foreach_id}' is used up",
                    )
                max_calls = foreach.budget.max_connector_calls
                if (
                    isinstance(node, ConnectorNode)
                    and max_calls is not None
                    and spent["connector_calls"] >= max_calls
                ):
                    raise NodeError(
                        CanonicalError.LIMIT_REACHED,
                        f"foreach '{foreach_id}' has used its connector calls",
                    )

    def backoff(self, policy: Any, key: str, attempt: int) -> float:
        base = policy.initial_backoff_ms * policy.backoff_multiplier ** (attempt - 1)
        delay_ms = min(base, policy.max_backoff_ms)
        if policy.jitter:
            # Seeded "full jitter": random-looking, but identical on replay.
            rng = random.Random(f"{self.record.execution_id}:{key}:{attempt}")  # noqa: S311
            delay_ms = rng.uniform(0, delay_ms)
        return delay_ms / 1000

    def parallel(self, node: ParallelNode, key: str, frame: Frame) -> _Outcome:
        started = self.now()
        results: dict[str, tuple[bool, Any, dict | None]] = {}
        winner: str | None = None
        first_error: dict[str, Any] | None = None
        for i, branch in enumerate(node.branches):
            child = frame.child(f"{key}/{branch.id}/")
            res = self.scope(branch, child)
            output = self.scope_output(branch, child) if res.ok else None
            results[branch.id] = (res.ok, output, res.error)
            if res.ok and node.join is JoinPolicy.ANY_SUCCESS:
                winner = branch.id
                self.cancel_rest(key, [b.id for b in node.branches[i + 1 :]])
                break
            if not res.ok:
                first_error = first_error or res.error
                if node.failure_policy is FailurePolicy.FAIL_FAST:
                    self.cancel_rest(key, [b.id for b in node.branches[i + 1 :]])
                    break
        if node.timeout_seconds is not None and self.now() - started > node.timeout_seconds:
            return self.failed(
                key,
                CanonicalError.EXECUTION_TIMED_OUT,
                f"parallel '{node.id}' exceeded timeout_seconds",
                reason=FailureReason.TIMEOUT,
            )
        if node.join is JoinPolicy.ALL_SUCCESS:
            if all(ok for ok, _, _ in results.values()) and len(results) == len(node.branches):
                return self.succeed(key, {"branches": {b: o for b, (_, o, _) in results.items()}})
            return self.branch_failure(key, first_error)
        if node.join is JoinPolicy.ANY_SUCCESS:
            if winner is not None:
                return self.succeed(key, {"winner": winner, "output": results[winner][1]})
            return self.branch_failure(key, first_error)
        branches = {}
        for b, (ok, out, err) in results.items():
            branches[b] = (
                {"status": "succeeded", "output": out} if ok else {"status": "failed", "error": err}
            )
        return self.succeed(key, {"branches": branches})

    def branch_failure(self, key: str, error: dict[str, Any] | None) -> _Outcome:
        error = error or _error(CanonicalError.INTERNAL_ERROR, "a branch failed", False, 1)
        inner = self.find_reason(key)
        return self.failed(
            key,
            CanonicalError(error["code"]),
            error["message"],
            reason=inner,
            retryable=error.get("retryable", False),
            attempts=error.get("attempts", 1),
        )

    def find_reason(self, prefix: str) -> FailureReason:
        """The reason of the first failed node inside a container, for the container's own error."""
        for k, entry in self.journal.items():
            if k.startswith(prefix + "/") or k.startswith(prefix + "["):
                if entry.get("status") == "failed":
                    return FailureReason(entry.get("reason", FailureReason.NON_RETRYABLE.value))
        return FailureReason.NON_RETRYABLE

    def cancel_rest(self, key: str, branch_ids: list[str]) -> None:
        for b in branch_ids:
            self.event(f"{key}/{b}/", "cancelled")

    def scope_output(self, scope: Scope, frame: Frame) -> Any:
        try:
            return resolve(scope.output, frame, self.ctx)
        except Absent:
            return None

    def foreach(self, node: ForeachNode, key: str, frame: Frame) -> _Outcome:
        try:
            items = resolve(node.items, frame, self.ctx)
        except Absent:
            return self.failed(key, CanonicalError.INVALID_INPUT, f"{node.items} is absent")
        if not isinstance(items, list):
            return self.failed(key, CanonicalError.INVALID_INPUT, f"{node.items} is not a list")
        if len(items) > node.max_items:
            return self.failed(
                key,
                CanonicalError.LIMIT_REACHED,
                f"{len(items)} items exceed max_items ({node.max_items})",
            )
        outputs: list[Any] = []
        seen: set[str] = set()
        for index, item in enumerate(items):
            probe = frame.child("")
            probe.each[node.id] = {"item": item, "index": index}
            try:
                item_key = str(resolve(node.item_key, probe, self.ctx))
            except Absent:
                return self.failed(key, CanonicalError.INVALID_INPUT, f"item {index} has no key")
            if item_key in seen:
                return self.failed(
                    key, CanonicalError.INVALID_INPUT, f"duplicate item key '{item_key}'"
                )
            seen.add(item_key)
            child = frame.child(f"{key}[{item_key}]/")
            child.each[node.id] = {"item": item, "index": index}
            child.foreach_prefixes[node.id] = f"{key}["
            res = self.scope(node.body, child)
            if not res.ok:
                remaining = [str(i) for i in range(index + 1, len(items))]
                if remaining:
                    self.event(key, "cancelled_items", items=remaining)
                return self.branch_failure(key, res.error)
            outputs.append(self.scope_output(node.body, child))
        return self.succeed(key, outputs)

    def approval(self, node: ApprovalNode, key: str, frame: Frame) -> _Outcome:
        entry = self.journal.get(key)
        if entry is None:
            payload = resolve_mapping(node.payload, frame, self.ctx)
            self.journal[key] = {
                "status": "waiting",
                "kind": "approval",
                "node_id": node.id,
                "token": self.engine._new_token(),
                "payload": payload,
                "payload_hash": payload_hash(payload),
                "approver_roles": list(node.approver_roles),
                "expires_at": self.now() + node.expires_after_seconds,
            }
            self.event(key, "awaiting_approval")
            self.save()
            raise _Suspend
        if self.now() >= entry["expires_at"]:
            return self.failed(
                key,
                CanonicalError.EXECUTION_TIMED_OUT,
                "the approval expired",
                reason=FailureReason.TIMEOUT,
            )
        raise _Suspend

    def wait(self, node: WaitNode, key: str) -> _Outcome:
        entry = self.journal.get(key)
        if entry is None:
            self.journal[key] = {
                "status": "waiting",
                "kind": "wait",
                "node_id": node.id,
                "signal": node.signal,
                "token": self.engine._new_token(),
                "deadline_at": self.now() + node.deadline_seconds,
            }
            self.event(key, "awaiting_signal", signal=node.signal)
            self.save()
            raise _Suspend
        if self.now() >= entry["deadline_at"]:
            return self.failed(
                key,
                CanonicalError.EXECUTION_TIMED_OUT,
                f"no '{node.signal}' signal before the deadline",
                reason=FailureReason.TIMEOUT,
            )
        raise _Suspend
