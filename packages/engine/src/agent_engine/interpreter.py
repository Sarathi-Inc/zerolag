"""The graph walk: node semantics, joins, foreach, approvals and waits (§6, §9).

The interpreter knows nothing about where it runs. It walks the workflow graph,
writes every node instance's result to the run's journal, and replays journaled
results instead of running nodes again. Time, tokens, checkpoints, executor
calls, sleeps and waits all go through a `Runtime` (see `runtime.py`).

Branches of a `parallel` node and items of a `foreach` run one after another,
in declared order. Concurrent branches arrive with the Temporal runtime (#59).
"""

from __future__ import annotations

import hashlib
import json
import random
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

from .cel_eval import CelEvalError, evaluate
from .errors import NodeError
from .executors import ConnectorCall, EmitCall, ModelCall, StepResult
from .runtime import Runtime
from .state import ExecutionRecord, FailureReason, RunStatus
from .values import Absent, Frame, RunContext, resolve, resolve_mapping

AnyNode = Any


class Suspend(Exception):
    """The run is paused on an approval or wait (runtimes that can't wait in place)."""


class Uncertain(Exception):
    """A side effect was dispatched but its outcome was never recorded."""

    def __init__(self, instance: str) -> None:
        super().__init__(instance)
        self.instance = instance


class RunTimedOut(Exception):
    """The run passed `limits.max_duration_seconds`."""


@dataclass
class Outcome:
    ok: bool
    output: Any = None
    error: dict[str, Any] | None = None
    next: str | None = None  # explicit successor (condition, approval)


@dataclass
class ScopeResult:
    ok: bool
    last: str
    error: dict[str, Any] | None = None


def payload_hash(payload: Any) -> str:
    """Canonical SHA-256 of a JSON payload; binds an approval to an exact action (§10)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def error_dict(
    code: CanonicalError, message: str, retryable: bool, attempts: int
) -> dict[str, Any]:
    """A node error in the shape ADR 0004 fixes for `nodes.<id>.error`."""
    return {"code": code.value, "message": message, "retryable": retryable, "attempts": attempts}


_error = error_dict


def record_event(
    record: ExecutionRecord, now: float, instance: str, event: str, **extra: Any
) -> None:
    record.trace.append({"at": now, "instance": instance, "event": event, **extra})


def find_node(spec: AgentSpec, node_id: str) -> AnyNode | None:
    """Find a node anywhere in the workflow, including branches and foreach bodies."""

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

    return search(spec.workflow.nodes)


class Interpreter:
    """Walks the workflow graph for one execution, replaying the journal.

    Everything that touches the outside world goes through `self.runtime`.
    """

    def __init__(
        self,
        spec: AgentSpec,
        record: ExecutionRecord,
        runtime: Runtime,
        output_validator: Draft202012Validator,
    ) -> None:
        self.spec = spec
        self.record = record
        self.runtime = runtime
        self.output_validator = output_validator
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
        self.runtime.checkpoint(self.record)

    def event(self, instance: str, event: str, **extra: Any) -> None:
        record_event(self.record, self.now(), instance, event, **extra)

    def now(self) -> float:
        return self.runtime.now()

    def check_deadline(self) -> None:
        if self.now() > self.record.deadline_at:
            raise RunTimedOut

    # --- walking -----------------------------------------------------------

    async def top_level(self, nodes: dict[str, AnyNode], entry: str) -> None:
        frame = Frame(prefix="")
        current: str | None = entry
        while current is not None:
            node = nodes[current]
            if isinstance(node, EndNode):
                self.finish(node, frame)
                return
            outcome = await self.node(node, frame)
            nxt = self.successor(node, outcome)
            if nxt is None:  # failure with no handler (success edges are required here)
                self.fail_run(current, outcome.error)
                return
            current = nxt

    async def scope(self, scope: Scope, frame: Frame) -> ScopeResult:
        nodes = {n.id: n for n in scope.nodes}
        current = scope.entry
        while True:
            node = nodes[current]
            outcome = await self.node(node, frame)
            nxt = self.successor(node, outcome)
            if nxt is None:
                return ScopeResult(outcome.ok, current, None if outcome.ok else outcome.error)
            current = nxt

    def successor(self, node: AnyNode, outcome: Outcome) -> str | None:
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
            self.output_validator.validate(output)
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

    async def node(self, node: AnyNode, frame: Frame) -> Outcome:
        key = frame.prefix + node.id
        entry = self.journal.get(key)
        if entry is not None and entry["status"] in ("succeeded", "failed"):
            outcome = self.replay(node, entry, frame)
            if outcome is not None:
                return outcome
        elif entry is not None and entry["status"] == "dispatched":
            raise Uncertain(key)

        if entry is None or entry["status"] != "waiting":
            self.check_deadline()
        outcome = await self.execute(node, key, frame)
        self.expose(node, outcome, frame)
        return outcome

    def replay(self, node: AnyNode, entry: dict[str, Any], frame: Frame) -> Outcome | None:
        """Rebuild a journaled outcome. Returns None if the node must run again."""
        if entry["status"] == "failed":
            outcome = Outcome(False, error=entry["error"])
        else:
            outcome = Outcome(True, output=entry.get("output"), next=entry.get("next"))
            if isinstance(node, ApprovalNode):
                current = payload_hash(resolve_mapping(node.payload, frame, self.ctx))
                if current != entry.get("approved_payload_hash"):
                    outcome = Outcome(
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

    def expose(self, node: AnyNode, outcome: Outcome, frame: Frame) -> None:
        if not outcome.ok:
            frame.errors[node.id] = outcome.error or {}
        elif not isinstance(node, StartNode | EndNode | ConditionNode | EmitNode):
            frame.outputs[node.id] = outcome.output

    async def execute(self, node: AnyNode, key: str, frame: Frame) -> Outcome:
        if isinstance(node, StartNode):
            return Outcome(True)
        if isinstance(node, ConditionNode):
            return await self.condition(node, key, frame)
        if isinstance(node, TransformNode):
            return await self.transform(node, key, frame)
        if isinstance(node, ModelNode | ConnectorNode | EmitNode):
            return await self.call(node, key, frame)
        if isinstance(node, ParallelNode):
            return await self.parallel(node, key, frame)
        if isinstance(node, ForeachNode):
            return await self.foreach(node, key, frame)
        if isinstance(node, ApprovalNode):
            return await self.approval(node, key, frame)
        if isinstance(node, WaitNode):
            return await self.wait(node, key, frame)
        raise AssertionError(f"unexpected node {node!r}")  # pragma: no cover

    def succeed(self, key: str, output: Any = None, **extra: Any) -> Outcome:
        self.journal[key] = {"status": "succeeded", "output": output, **extra}
        self.event(key, "succeeded")
        self.save()
        return Outcome(True, output=output, next=extra.get("next"))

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
    ) -> Outcome:
        error = _error(code, message, retryable, attempts)
        self.journal[key] = {"status": "failed", "error": error, "reason": reason.value, **extra}
        self.event(key, "failed", code=code.value, reason=reason.value)
        self.save()
        return Outcome(False, error=error)

    # --- node types --------------------------------------------------------

    async def condition(self, node: ConditionNode, key: str, frame: Frame) -> Outcome:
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

    async def transform(self, node: TransformNode, key: str, frame: Frame) -> Outcome:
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

    async def call(
        self, node: ModelNode | ConnectorNode | EmitNode, key: str, frame: Frame
    ) -> Outcome:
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
                result = await self.dispatch(node, key, frame, attempt, idempotency_key)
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
                    await self.runtime.sleep(delay)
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

    async def dispatch(
        self,
        node: ModelNode | ConnectorNode | EmitNode,
        key: str,
        frame: Frame,
        attempt: int,
        idempotency_key: str,
    ) -> StepResult:
        eid = self.record.execution_id
        if isinstance(node, ModelNode):
            cfg = self.spec.models[node.model]
            return await self.runtime.execute(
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
            return await self.runtime.execute(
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
        return await self.runtime.execute(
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
                foreach = find_node(self.spec, foreach_id)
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

    async def parallel(self, node: ParallelNode, key: str, frame: Frame) -> Outcome:
        started = self.now()
        results: dict[str, tuple[bool, Any, dict | None]] = {}
        winner: str | None = None
        first_error: dict[str, Any] | None = None
        for i, branch in enumerate(node.branches):
            child = frame.child(f"{key}/{branch.id}/")
            res = await self.scope(branch, child)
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

    def branch_failure(self, key: str, error: dict[str, Any] | None) -> Outcome:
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

    async def foreach(self, node: ForeachNode, key: str, frame: Frame) -> Outcome:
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
            res = await self.scope(node.body, child)
            if not res.ok:
                remaining = [str(i) for i in range(index + 1, len(items))]
                if remaining:
                    self.event(key, "cancelled_items", items=remaining)
                return self.branch_failure(key, res.error)
            outputs.append(self.scope_output(node.body, child))
        return self.succeed(key, outputs)

    async def approval(self, node: ApprovalNode, key: str, frame: Frame) -> Outcome:
        if key not in self.journal:
            payload = resolve_mapping(node.payload, frame, self.ctx)
            self.journal[key] = {
                "status": "waiting",
                "kind": "approval",
                "node_id": node.id,
                "token": self.runtime.new_token(),
                "payload": payload,
                "payload_hash": payload_hash(payload),
                "approver_roles": list(node.approver_roles),
                "expires_at": self.now() + node.expires_after_seconds,
            }
            self.event(key, "awaiting_approval")
            self.save()
        return await self.await_decision(
            node, key, frame, self.journal[key]["expires_at"], "the approval expired"
        )

    async def wait(self, node: WaitNode, key: str, frame: Frame) -> Outcome:
        if key not in self.journal:
            self.journal[key] = {
                "status": "waiting",
                "kind": "wait",
                "node_id": node.id,
                "signal": node.signal,
                "token": self.runtime.new_token(),
                "deadline_at": self.now() + node.deadline_seconds,
            }
            self.event(key, "awaiting_signal", signal=node.signal)
            self.save()
        return await self.await_decision(
            node,
            key,
            frame,
            self.journal[key]["deadline_at"],
            f"no '{node.signal}' signal before the deadline",
        )

    async def await_decision(
        self, node: AnyNode, key: str, frame: Frame, deadline_at: float, timeout_message: str
    ) -> Outcome:
        """Wait for a signal or approval to resolve `key`, or for its deadline to pass."""
        resolved = await self.runtime.wait_for(self.record, key, deadline_at)
        if not resolved:
            return self.failed(
                key,
                CanonicalError.EXECUTION_TIMED_OUT,
                timeout_message,
                reason=FailureReason.TIMEOUT,
            )
        # Resolved while this walk was waiting (the Temporal runtime). The in-memory
        # runtime never gets here: it suspends, and the next walk replays the entry.
        outcome = self.replay(node, self.journal[key], frame)
        return outcome if outcome is not None else Outcome(True)

    # --- entry point --------------------------------------------------------

    async def run(self) -> None:
        """Walk the workflow from `start`. Raises Suspend, Uncertain or RunTimedOut."""
        self.check_deadline()
        start = next(n for n in self.spec.workflow.nodes if isinstance(n, StartNode))
        nodes = {n.id: n for n in self.spec.workflow.nodes}
        await self.top_level(nodes, start.id)
