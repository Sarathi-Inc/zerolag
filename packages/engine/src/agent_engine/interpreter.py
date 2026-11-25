"""The graph walk: node semantics, joins, foreach, approvals and waits (§6, §9).

The interpreter knows nothing about where it runs. It walks the workflow graph,
writes every node instance's result to the run's journal, and replays journaled
results instead of running nodes again. Time, tokens, checkpoints, executor
calls, sleeps and waits all go through a `Runtime` (see `runtime.py`).

Branches of a `parallel` node and items of a `foreach` run one after another,
in declared order. Concurrent branches arrive with the Temporal runtime (#59).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError

from agent_spec import AgentSpec, CanonicalError
from agent_spec.catalog import PLATFORM_CONNECTOR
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
from .executors import ConnectorCall, EmitCall, ModelCall
from .operations import idempotency_key, operation_id, request_hash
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


MAX_RETRY_AFTER = 3600.0  # seconds: a longer Retry-After is capped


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
            conversation=record.conversation,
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
        if isinstance(node, ConnectorNode):
            refused = self.unauthorized(node)
            if refused:
                return self.failed(key, CanonicalError.NOT_AUTHORIZED, refused, attempts=0)
            # Before anything is held or journaled: an expired authorisation is renewed
            # only after a recheck, or the run stops here (AuthorizationLapsed, #26).
            authorize = getattr(self.runtime, "authorize", None)
            if authorize is not None:
                await authorize(self.record)
        policy = self.spec.retry_policies.get(node.retry_policy) if node.retry_policy else None
        max_attempts = policy.max_attempts if policy else 1
        retryable_codes = set(policy.retryable_errors) if policy else set()
        side_effects = node.side_effects
        cost = 0.0
        tokens = 0
        calls = 0
        attempt = 0
        while True:
            attempt += 1
            try:
                request = self.build_call(node, key, frame, attempt)
                self.reserve(node, key, frame, request)
                request = self.priced(request)
                try:
                    if side_effects:
                        req_hash = self.request_hash_of(request)
                        self.journal[key] = {
                            "status": "dispatched",
                            "attempt": attempt,
                            "request_hash": req_hash,
                            "operation_id": operation_id(self.record.execution_id, key, req_hash),
                        }
                        self.save()
                    self.event(key, "started", attempt=attempt)
                    started = self.now()
                    result = await self.runtime.execute(request)
                finally:
                    self.record.reservations.pop(key, None)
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
                    if err.retry_after:
                        # The provider said when to come back (429 Retry-After), up to an hour.
                        delay = max(delay, min(float(err.retry_after), MAX_RETRY_AFTER))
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

    def unauthorized(self, node: ConnectorNode) -> str | None:
        """Why this connector call is refused, or None (acceptance #24).

        The validator already ties every connector node to the spec's declarations
        and permissions; this is checked again here because the spec reaches the
        workflow as data. The caller's own grants come from the trusted context.
        """
        action = f"{node.connector}.{node.action}"
        use = self.spec.connectors.get(node.connector)
        if use is None or node.action not in use.actions:
            return f"'{action}' is not declared in the spec's connectors"
        if action not in self.spec.permissions.connector_actions:
            return f"'{action}' is not in the spec's permissions.connector_actions"
        held = self.record.caller_actions
        if held is not None and action not in held:
            return f"the caller is not permitted to use '{action}'"
        return None

    def build_call(
        self,
        node: ModelNode | ConnectorNode | EmitNode,
        key: str,
        frame: Frame,
        attempt: int,
    ) -> ModelCall | ConnectorCall | EmitCall:
        eid = self.record.execution_id
        # Identity rides beside the data, from the trusted envelope only (#76).
        identity = {
            "tenant_id": self.record.tenant_id,
            "principal_id": self.record.principal_id,
        }
        if isinstance(node, ModelNode):
            cfg = self.spec.models[node.model]
            return ModelCall(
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
                fallbacks=tuple(f"{f.provider}/{f.model_id}" for f in cfg.fallbacks),
                stream=self.stream_of(node),
                **identity,
            )
        if isinstance(node, ConnectorNode):
            data = resolve_mapping(node.input, frame, self.ctx)
            req = request_hash(node.connector, node.action, data)
            use = self.spec.connectors[node.connector]
            platform = self.platform_policy(node)
            return ConnectorCall(
                platform=platform,
                connector_id=None if platform is not None else use.connector_id,
                connector_version=None if platform is not None else use.version,
                connection_id=None if platform is not None else self.record.binding(node.connector),
                package=None if platform is not None else self.record.package,
                files=self.record.files,  # platform actions read files too (#245)
                execution_id=eid,
                node_id=node.id,
                instance=key,
                connector=node.connector,
                action=node.action,
                input=data,
                idempotency_key=idempotency_key(eid, key, req),
                side_effects=node.side_effects,
                attempt=attempt,
                **identity,
            )
        data = resolve_mapping(node.payload, frame, self.ctx)
        req = request_hash(node.destination, "emit", data)
        return EmitCall(
            execution_id=eid,
            node_id=node.id,
            instance=key,
            destination=node.destination,
            payload=data,
            idempotency_key=idempotency_key(eid, key, req),
            attempt=attempt,
            **identity,
        )

    def stream_of(self, node: ModelNode) -> str | None:
        """A chat agent's reply node streams its text, on its conversation's channel."""
        chat = self.spec.chat
        if chat is None or node.id != chat.reply or not self.record.conversation:
            return None
        from .executors import stream_channel

        return stream_channel(self.record.tenant_id, self.record.conversation["id"])

    def platform_policy(self, node: ConnectorNode) -> dict[str, Any] | None:
        """What a platform action needs from the spec, or None for other connectors."""
        use = self.spec.connectors.get(node.connector)
        if use is None or use.connector_id != PLATFORM_CONNECTOR:
            return None
        memory, knowledge = self.spec.memory, self.spec.knowledge
        return {
            "agent_id": self.spec.id,
            "memory": None
            if memory is None
            else {
                "categories": list(memory.categories),
                "retention_days": memory.retention_days,
                "max_records_per_retrieval": memory.max_records_per_retrieval,
                "access": self.spec.permissions.memory.value,
            },
            "knowledge": None
            if knowledge is None
            else {
                "sources": [s.source_id for s in knowledge.sources],
                "top_k": knowledge.top_k,
                "access": self.spec.permissions.knowledge.value,
            },
        }

    @staticmethod
    def request_hash_of(call: ModelCall | ConnectorCall | EmitCall) -> str:
        if isinstance(call, ConnectorCall):
            return request_hash(call.connector, call.action, call.input)
        if isinstance(call, EmitCall):
            return request_hash(call.destination, "emit", call.payload)
        return request_hash(call.model, "model", call.input)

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

    def priced(self, call: ModelCall | ConnectorCall | EmitCall) -> Any:
        """Attach the call's pinned prices and maximum cost, if the runtime bills (#127)."""
        billing = getattr(self.runtime, "billing", None)
        info = billing(call) if billing is not None else None
        if info is None or isinstance(call, EmitCall):
            return call
        import dataclasses

        return dataclasses.replace(call, billing=info)

    def reserve(
        self, node: AnyNode, key: str, frame: Frame, call: ModelCall | ConnectorCall | EmitCall
    ) -> None:
        """Hold this call's maximum cost before it starts (§14).

        Committed usage plus budget held by calls in flight plus this call must fit
        every limit, so concurrent branches can't spend the same remaining balance.
        The check and the hold happen with no `await` in between, so they are atomic
        on a single-threaded event loop (and in a Temporal workflow).
        """
        hold = {
            "cost_credits": float(self.runtime.estimate_cost(call)),
            "tokens": float(node.max_output_tokens) if isinstance(node, ModelNode) else 0.0,
            "connector_calls": 1.0 if isinstance(node, ConnectorNode) else 0.0,
        }
        limits = self.spec.limits
        self._check_scope(
            "",
            hold,
            cost=limits.max_cost_credits,
            tokens=limits.max_model_tokens,
            calls=limits.max_connector_calls,
            what="limits",
        )
        for f in frame.chain():
            for foreach_id, prefix in f.foreach_prefixes.items():
                foreach = find_node(self.spec, foreach_id)
                self._check_scope(
                    prefix,
                    hold,
                    cost=foreach.budget.max_cost_credits,
                    tokens=None,
                    calls=foreach.budget.max_connector_calls,
                    what=f"the budget of foreach '{foreach_id}'",
                )
        self.record.reservations[key] = hold

    def _check_scope(
        self,
        prefix: str,
        hold: dict[str, float],
        *,
        cost: float,
        tokens: int | None,
        calls: int | None,
        what: str,
    ) -> None:
        used = self.record.usage(prefix)
        held = self.record.reserved(prefix)
        spent = used["cost_credits"] + held["cost_credits"]
        # With no estimate, a call may start while any balance is left (the
        # in-flight exposure §14 asks us to bound and disclose).
        if spent >= cost or (hold["cost_credits"] and spent + hold["cost_credits"] > cost):
            raise NodeError(CanonicalError.BUDGET_EXCEEDED, f"{what}: max_cost_credits is used up")
        if (
            tokens is not None
            and hold["tokens"]
            and used["tokens"] + held["tokens"] + hold["tokens"] > tokens
        ):
            raise NodeError(CanonicalError.LIMIT_REACHED, f"{what}: max_model_tokens is used up")
        if (
            calls is not None
            and hold["connector_calls"]
            and used["connector_calls"] + held["connector_calls"] + 1 > calls
        ):
            raise NodeError(CanonicalError.LIMIT_REACHED, f"{what}: max_connector_calls is used up")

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
        if self.runtime.concurrent():
            results, winner, first_error = await self.parallel_concurrently(node, key, frame)
            return self.join(node, key, started, results, winner, first_error)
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
        return self.join(node, key, started, results, winner, first_error)

    def join(
        self,
        node: ParallelNode,
        key: str,
        started: float,
        results: dict[str, tuple[bool, Any, dict | None]],
        winner: str | None,
        first_error: dict[str, Any] | None,
    ) -> Outcome:
        """Apply the join policy to the branches that finished (ADR 0002)."""
        if node.timeout_seconds is not None and self.now() - started > node.timeout_seconds:
            return self.failed(
                key,
                CanonicalError.EXECUTION_TIMED_OUT,
                f"parallel '{node.id}' exceeded timeout_seconds",
                reason=FailureReason.TIMEOUT,
            )
        if node.join is JoinPolicy.ALL_SUCCESS:
            if all(ok for ok, _, _ in results.values()) and len(results) == len(node.branches):
                outputs = {b.id: results[b.id][1] for b in node.branches}  # declared order
                return self.succeed(key, {"branches": outputs})
            return self.branch_failure(key, first_error)
        if node.join is JoinPolicy.ANY_SUCCESS:
            if winner is not None:
                return self.succeed(key, {"winner": winner, "output": results[winner][1]})
            return self.branch_failure(key, first_error)
        branches = {}
        for branch in node.branches:
            ok, out, err = results[branch.id]
            branches[branch.id] = (
                {"status": "succeeded", "output": out} if ok else {"status": "failed", "error": err}
            )
        return self.succeed(key, {"branches": branches})

    async def parallel_concurrently(
        self, node: ParallelNode, key: str, frame: Frame
    ) -> tuple[dict[str, tuple[bool, Any, dict | None]], str | None, dict[str, Any] | None]:
        """Run branches at the same time, up to max_concurrency, in completion order."""

        def job(branch: Scope) -> Callable[[], Awaitable[tuple[bool, Any, dict | None]]]:
            async def run() -> tuple[bool, Any, dict | None]:
                child = frame.child(f"{key}/{branch.id}/")
                res = await self.scope(branch, child)
                output = self.scope_output(branch, child) if res.ok else None
                return res.ok, output, res.error

            return run

        def stop(result: tuple[bool, Any, dict | None]) -> bool:
            ok = result[0]
            if node.join is JoinPolicy.ANY_SUCCESS:
                return ok
            return not ok and node.failure_policy is FailurePolicy.FAIL_FAST

        finished, cancelled = await self.run_concurrently(
            [(b.id, job(b)) for b in node.branches], node.max_concurrency, stop
        )
        self.cancel_rest(key, cancelled)
        results = dict(finished)
        winner = next((b for b, (ok, _, _) in finished if ok), None)
        if node.join is not JoinPolicy.ANY_SUCCESS:
            winner = None
        first_error = next((err for _, (ok, _, err) in finished if not ok), None)
        return results, winner, first_error

    async def run_concurrently(
        self,
        jobs: list[tuple[str, Callable[[], Awaitable[Any]]]],
        limit: int,
        stop: Callable[[Any], bool],
    ) -> tuple[list[tuple[str, Any]], list[str]]:
        """Run jobs concurrently, at most `limit` at a time.

        Returns (finished jobs in completion order, IDs of jobs cancelled before
        finishing). When `stop(result)` is true for a finished job, the rest are
        cancelled. Completion order comes from a FIFO queue the jobs feed
        themselves, so it is deterministic under Temporal's event loop.
        A control exception (Suspend, Uncertain, RunTimedOut) from any job cancels
        the others and is re-raised.
        """
        gate = asyncio.Semaphore(limit)
        done: asyncio.Queue[tuple[str, Any, BaseException | None]] = asyncio.Queue()

        async def run(job_id: str, fn: Callable[[], Awaitable[Any]]) -> None:
            try:
                async with gate:
                    result = await fn()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                done.put_nowait((job_id, None, exc))
                return
            done.put_nowait((job_id, result, None))

        tasks = {job_id: asyncio.ensure_future(run(job_id, fn)) for job_id, fn in jobs}
        finished: list[tuple[str, Any]] = []
        try:
            while len(finished) < len(tasks):
                job_id, result, exc = await done.get()
                if exc is not None:
                    raise exc
                finished.append((job_id, result))
                if stop(result):
                    break
        finally:
            pending = [task for task in tasks.values() if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        ended = {job_id for job_id, _ in finished}
        return finished, [job_id for job_id in tasks if job_id not in ended]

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
        if self.runtime.concurrent():
            return await self.foreach_concurrently(node, key, frame, items)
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

    async def foreach_concurrently(
        self, node: ForeachNode, key: str, frame: Frame, items: list[Any]
    ) -> Outcome:
        """Run items at the same time, up to max_concurrency. Outputs keep item order."""
        keys: list[str] = []
        for index, item in enumerate(items):
            probe = frame.child("")
            probe.each[node.id] = {"item": item, "index": index}
            try:
                item_key = str(resolve(node.item_key, probe, self.ctx))
            except Absent:
                return self.failed(key, CanonicalError.INVALID_INPUT, f"item {index} has no key")
            if item_key in keys:
                return self.failed(
                    key, CanonicalError.INVALID_INPUT, f"duplicate item key '{item_key}'"
                )
            keys.append(item_key)

        def job(index: int) -> Callable[[], Awaitable[tuple[bool, Any, dict | None]]]:
            async def run() -> tuple[bool, Any, dict | None]:
                child = frame.child(f"{key}[{keys[index]}]/")
                child.each[node.id] = {"item": items[index], "index": index}
                child.foreach_prefixes[node.id] = f"{key}["
                res = await self.scope(node.body, child)
                output = self.scope_output(node.body, child) if res.ok else None
                return res.ok, output, res.error

            return run

        finished, cancelled = await self.run_concurrently(
            [(str(i), job(i)) for i in range(len(items))],
            node.max_concurrency,
            lambda result: not result[0],
        )
        failure = next((r for _, r in finished if not r[0]), None)
        if failure is not None:
            if cancelled:
                self.event(key, "cancelled_items", items=cancelled)
            return self.branch_failure(key, failure[2])
        by_index = {int(i): r[1] for i, r in finished}
        return self.succeed(key, [by_index[i] for i in range(len(items))])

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
        # Nothing is in flight when a walk starts; holds left by a crashed walk are stale.
        self.record.reservations.clear()
        self.check_deadline()
        start = next(n for n in self.spec.workflow.nodes if isinstance(n, StartNode))
        nodes = {n.id: n for n in self.spec.workflow.nodes}
        await self.top_level(nodes, start.id)
