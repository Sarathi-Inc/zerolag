"""The agent run workflow: the shared interpreter on a Temporal runtime (#54, ADR 0005).

* Workflow ID = `execution_id`.
* Model, connector and emit calls are activities with a single Temporal attempt;
  the interpreter applies the spec's retry policy, so attempts are journaled
  exactly as in memory.
* Approvals and waits are Workflow Updates. Their validators run the same rules
  as the in-memory engine (`agent_engine.signals`) on a copy of the record, so a
  bad token, role, hash or late decision is rejected without touching the run.
* Waits and approval expiry are durable timers; the run deadline is absolute.
* A side-effecting call whose outcome is unknown (the activity timed out or the
  worker died) moves the run to `needs_reconciliation`. It is never retried
  blindly (§10). The `reconcile` update settles it and the walk continues.
* Cancelling the workflow cancels the run and records why.
* A run from a verified package (#115) records the package's digest, and releases
  its sandbox in a final activity when it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, NoReturn

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    WorkflowAlreadyStartedError,
)
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from jsonschema import Draft202012Validator

    from agent_engine import (
        ConnectorCall,
        EmitCall,
        ExecutionRecord,
        FailureReason,
        Interpreter,
        ModelCall,
        NodeError,
        RunStatus,
        StepResult,
    )
    from agent_engine import signals as rules
    from agent_engine.errors import AuthorizationLapsed, SignalRejected
    from agent_engine.interpreter import (
        RunTimedOut,
        Uncertain,
        error_dict,
        find_node,
        record_event,
    )
    from agent_engine.rates import RateCard
    from agent_spec import AgentSpec, CanonicalError, parse_spec

    from .activities import (
        NODE_ERROR,
        REFUSED,
        UNCERTAIN,
        DeliveryAttempt,
        ReauthorizeRequest,
        ReleaseRequest,
        RunFinished,
        SettleRequest,
        WebhookEvent,
    )
    from .ids import scoped_id
    from .run_state import FIRST_SEQ, STATE_PATCH, RunState, read_model
    from .webhooks import EMIT_EVENT

DEFAULT_ACTIVITY_TIMEOUT = timedelta(minutes=5)

# workflow.patched IDs. Never rename or remove one while a run that used it may be open.
CONCURRENT_SCOPES_PATCH = "concurrent-scopes-v1"
OPERATION_JOURNAL_PATCH = "operation-journal-v1"
SANDBOX_RELEASE_PATCH = "sandbox-release-v1"
RUN_FINISHED_PATCH = "run-finished-v1"
# RUN_STATE_PATCH (run_state.STATE_PATCH): the read model saved as it changes (#239)
AUTHORIZATION_RENEWAL_PATCH = "authorization-renewal-v1"
WEBHOOKS_PATCH = "webhooks-v1"
EMIT_WEBHOOKS_PATCH = "emit-webhooks-v1"  # an emit is an agent.emit webhook event (#200)
# A run cancelled while a step runs is cancelled, not failed (#207).
CANCEL_MID_STEP_PATCH = "cancel-mid-step-v1"
# A step cut off by a stopping worker runs again on another one, if it changes nothing
# outside (#254). The SDK fails it with this type, once the shutdown grace is over.
WORKER_SHUTDOWN_PATCH = "worker-shutdown-retry-v1"
WORKER_SHUTDOWN = "WorkerShutdown"
SHUTDOWN_RETRIES = 10  # workers stopping one after another, as a deployment rolls
WEBHOOK_ATTEMPTS = 8  # 30s, 1m, 2m, ... an hour at most between them: about an hour in all


# --- inputs ------------------------------------------------------------------------


@dataclass
class RunInput:
    spec: dict[str, Any]
    input: dict[str, Any]
    execution_id: str
    idempotency_key: str | None = None
    # The trusted envelope (RunContext.as_dict()), set by TemporalEngine.start (#76).
    context: dict[str, Any] | None = None
    # The verified package `spec` came from, by digest (ADR 0010, #115).
    package: str | None = None
    # The rate card pinned at admission (#127): the run's estimates and prices.
    rates: dict[str, Any] | None = None
    # A chat agent's conversation, as the gateway admitted it (ADR 0020 §2): {id,
    # history}. Data, not trust; in the run's payload, so encrypted like the rest.
    conversation: dict[str, Any] | None = None


@dataclass
class ApproveRequest:
    instance: str
    token: str
    decision: str
    approver: str
    role: str
    payload_hash: str


@dataclass
class SignalRequest:
    instance: str
    token: str
    signal: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReconcileRequest:
    instance: str
    succeeded: bool
    output: Any = None
    error_code: str = CanonicalError.CONNECTOR_ERROR.value


# --- the runtime -------------------------------------------------------------------


def _cut_off(err: ActivityError) -> bool:
    """The step's worker stopped before it finished (the SDK's failure, past the
    shutdown grace): nothing about the step itself went wrong."""
    cause = err.cause
    return isinstance(cause, ApplicationError) and cause.type == WORKER_SHUTDOWN


class TemporalRuntime:
    """`agent_engine.Runtime` on Temporal's deterministic workflow APIs."""

    def __init__(self, spec: AgentSpec, rates: RateCard | None = None) -> None:
        self.spec = spec
        self.rates = rates  # the run's pinned rate card (#127), or none: nothing billed

    def now(self) -> float:
        return workflow.now().timestamp()

    def new_token(self) -> str:
        # Deterministic under replay (seeded by Temporal) and unguessable to callers.
        # Workflow payloads are encrypted by the payload codec (#57).
        return workflow.uuid4().hex + workflow.uuid4().hex

    def concurrent(self) -> bool:
        """Branches and foreach items run at the same time (#59).

        Gated with `workflow.patched` so runs that started before this change
        keep running their branches one at a time, as their histories record.
        """
        return workflow.patched(CONCURRENT_SCOPES_PATCH)

    def estimate_cost(self, call: ModelCall | ConnectorCall | EmitCall) -> float:
        """The call's maximum cost, from the run's pinned rate card (#127).

        The interpreter holds it against the run's limits before the call starts, so
        parallel branches can't spend the same remaining budget (acceptance #20).
        Without a rate card (development) nothing is estimated, and credits are
        checked against committed and held spend only.
        """
        return self.rates.estimate(call) if self.rates is not None else 0.0

    def billing(self, call: ModelCall | ConnectorCall | EmitCall) -> dict[str, Any] | None:
        """The call's prices and maximum cost, for the activity's ledger hold."""
        if self.rates is None:
            return None
        return self.rates.billing(call, agent_id=self.spec.id, agent_version=self.spec.version)

    def checkpoint(self, record: ExecutionRecord) -> None:
        """Nothing to do: Temporal's event history is the durable record."""

    async def authorize(self, record: ExecutionRecord) -> None:
        """Before a connector call: once the run's authorisation has expired, renew it
        only after a recheck (ADR 0012 §5, acceptance #26), or stop the run."""
        context = record.context or {}
        until = context.get("authorized_until")
        if until is None or self.now() < until:
            return
        if not workflow.patched(AUTHORIZATION_RENEWAL_PATCH):
            return  # runs started before rechecks existed replay as they ran
        try:
            renewed = await workflow.execute_activity(
                "agent.reauthorize",
                ReauthorizeRequest(dict(context)),
                result_type=float,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except ActivityError as err:
            cause = err.cause
            if isinstance(cause, ApplicationError) and cause.type == REFUSED:
                raise AuthorizationLapsed(cause.message) from None
            # A recheck that can't be made isn't a renewal: fail closed.
            raise AuthorizationLapsed(f"the authorisation couldn't be rechecked: {cause}") from None
        record.context = {**context, "authorized_until": renewed}
        record_event(record, self.now(), "", "authorization_renewed")

    async def execute(self, call: ModelCall | ConnectorCall | EmitCall) -> StepResult:
        if isinstance(call, EmitCall) and call.tenant_id and workflow.patched(EMIT_WEBHOOKS_PATCH):
            return await self._emit(call)
        node = find_node(self.spec, call.node_id)
        timeout = getattr(node, "timeout_seconds", None)
        activity = {
            ModelCall: "agent.model",
            ConnectorCall: "agent.connector",
            EmitCall: "agent.emit",
        }[type(call)]
        side_effects = bool(getattr(node, "side_effects", False))
        cut_off = 0
        while True:
            try:
                return await workflow.execute_activity(
                    activity,
                    call,
                    result_type=StepResult,
                    start_to_close_timeout=timedelta(seconds=timeout)
                    if timeout
                    else DEFAULT_ACTIVITY_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
            except ActivityError as err:
                if (
                    _cut_off(err)
                    and not side_effects
                    and cut_off < SHUTDOWN_RETRIES
                    and workflow.patched(WORKER_SHUTDOWN_PATCH)
                ):
                    # Its worker stopped before it finished (#254). It changes nothing
                    # outside, so it runs again, on another worker: the same call, so a
                    # model call's hold is the same one, settled once (ADR 0011 §4). A
                    # step that writes never comes here: its outcome is unknown, below.
                    cut_off += 1
                    workflow.logger.warning(
                        "step %s was cut off by a stopping worker; running it again (%d)",
                        call.instance, cut_off,
                    )  # fmt: skip
                    continue
                self._step_failed(err, call, side_effects)

    def _step_failed(self, err: ActivityError, call: Any, side_effects: bool) -> NoReturn:
        """What a step's failure means for the run: its error, unknown, or cancelled."""
        cause = err.cause
        if isinstance(cause, ApplicationError) and cause.type == UNCERTAIN:
            raise Uncertain(call.instance) from None  # the journal says: don't guess
        if isinstance(cause, ApplicationError) and cause.type == NODE_ERROR:
            details = list(cause.details or ())
            code = details[0] if details else CanonicalError.INTERNAL_ERROR.value
            retry_after = details[1] if len(details) > 1 else None
            raise NodeError(code, cause.message, retry_after=retry_after) from None
        if (
            isinstance(cause, CancelledError)
            and not side_effects
            and workflow.patched(CANCEL_MID_STEP_PATCH)
        ):
            # The run is being cancelled while this step runs: it changes nothing
            # outside, so the run is cancelled, not failed (#207). A step that writes
            # is never assumed undone: it falls through to Uncertain, below.
            raise asyncio.CancelledError() from None
        if side_effects:
            # The provider may or may not have acted (§10): never guess.
            raise Uncertain(call.instance) from None
        raise NodeError(
            CanonicalError.EXECUTION_TIMED_OUT
            if "timeout" in type(cause).__name__.lower()
            else CanonicalError.INTERNAL_ERROR,
            str(cause or err),
        ) from None

    async def _emit(self, call: EmitCall) -> StepResult:
        """An emit is an `agent.emit` event for the tenant's webhooks (#200): recorded
        for each webhook that takes it (the outbox), then delivered by its own durable
        workflow, signed and retried, as run events are. Its ID is the step's, so a
        replay never records or sends it twice. With no webhook to take it, the step
        fails and says so: nothing is reported sent that isn't on its way."""
        event_id = f"{call.execution_id}:agent.emit:{call.instance}"
        event = WebhookEvent(
            tenant_id=call.tenant_id,  # type: ignore[arg-type]
            event_id=event_id,
            event_type=EMIT_EVENT,
            execution_id=call.execution_id,
            created_at=workflow.now().isoformat(),
            data={
                "run_id": call.execution_id,
                "agent_id": self.spec.id,
                "agent_version": self.spec.version,
                "node_id": call.node_id,
                "destination": call.destination,
                # What the agent sends is the event itself: a webhook that takes
                # agent.emit gets it, whether or not it asked for runs' outputs.
                "payload": dict(call.payload),
            },
            private={},
        )
        try:
            recorded = await workflow.execute_activity(
                "agent.webhook_events",
                event,
                result_type=dict,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except ActivityError as err:
            raise NodeError(
                CanonicalError.INTERNAL_ERROR, f"the event couldn't be recorded: {err.cause}"
            ) from None
        deliveries = recorded["deliveries"]
        if not deliveries:
            raise NodeError(
                CanonicalError.CONNECTION_REQUIRED,
                f"no webhook takes {EMIT_EVENT} events: an admin must register one "
                f"(POST /v1/webhooks with events [{EMIT_EVENT}]) before this agent can send",
            )
        for delivery in deliveries:
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    WebhookDeliveryWorkflow.run,
                    DeliveryRef(call.tenant_id, delivery, recorded["backoff_seconds"]),  # type: ignore[arg-type]
                    id=scoped_id("whd", call.tenant_id, delivery),  # type: ignore[arg-type]
                    parent_close_policy=ParentClosePolicy.ABANDON,
                )
        return StepResult({"event_id": event_id, "webhooks": len(deliveries)})

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def wait_for(self, record: ExecutionRecord, instance: str, deadline_at: float) -> bool:
        def resolved() -> bool:
            return record.journal[instance]["status"] != "waiting"

        remaining = deadline_at - self.now()
        if resolved():
            return True
        if remaining <= 0:
            return False
        entry = record.journal[instance]
        if entry.get("kind") == "approval":
            await notify(
                record,
                "run.waiting_for_approval",
                instance=instance,
                data={
                    "status": RunStatus.WAITING.value,  # it's about to wait, here
                    "approval": {
                        "instance": instance,
                        "node_id": entry.get("node_id"),
                        "approver_roles": entry.get("approver_roles"),
                        "expires_at": _iso(entry.get("expires_at")),
                        "payload_hash": entry.get("payload_hash"),
                    },
                },
                private={"approval_payload": entry.get("payload")},
            )
        # Waiting in place: the run shows as `waiting` while the walk is parked here.
        record.status = RunStatus.WAITING
        record_event(record, self.now(), "", "waiting")
        try:
            await workflow.wait_condition(resolved, timeout=timedelta(seconds=remaining))
        except TimeoutError:
            return resolved()
        finally:
            if record.status is RunStatus.WAITING:  # not cancelled meanwhile
                record.status = RunStatus.RUNNING
        return True


# --- the workflow ------------------------------------------------------------------


def _as_dict(record: ExecutionRecord) -> dict[str, Any]:
    return json.loads(record.to_json())


@workflow.defn(name="AgentRun")
class AgentRunWorkflow:
    def __init__(self) -> None:
        self.spec: AgentSpec | None = None
        self.record: ExecutionRecord | None = None
        self.settlement: SettleRequest | None = None  # set by the reconcile update
        self.saved_state: dict[str, Any] | None = None  # the read model last saved (#239)
        self.state_seq = FIRST_SEQ  # the gateway saved 1 at admission
        self.state_done = False  # the run has ended: the saver stops

    @workflow.run
    async def run(self, inp: RunInput) -> dict[str, Any]:
        spec = self.spec = parse_spec(inp.spec)
        now = workflow.now().timestamp()
        record = self.record = ExecutionRecord(
            execution_id=inp.execution_id,
            agent_id=spec.id,
            agent_version=spec.version,
            idempotency_key=inp.idempotency_key,
            input=inp.input,
            started_at=now,
            deadline_at=now + spec.limits.max_duration_seconds,
            context=inp.context,
            package=inp.package,
            conversation=inp.conversation,
        )
        admitted: dict[str, Any] = {}
        if inp.package:
            admitted["package"] = inp.package
        if inp.rates:
            admitted["rates_version"] = inp.rates.get("version")
        record_event(record, now, "", "admitted", **admitted)
        saver = None
        if record.tenant_id is not None and workflow.patched(STATE_PATCH):
            saver = asyncio.create_task(self._keep_state(record))
        interpreter = Interpreter(
            spec,
            record,
            TemporalRuntime(spec, RateCard.parse(inp.rates) if inp.rates else None),
            Draft202012Validator(spec.contract.output),
        )
        try:
            while not record.status.terminal:
                record.status = RunStatus.RUNNING
                try:
                    await interpreter.run()
                except Uncertain as exc:
                    await notify(record, "run.needs_reconciliation", instance=exc.instance)
                    record.status = RunStatus.NEEDS_RECONCILIATION
                    record.error = error_dict(
                        CanonicalError.CONNECTOR_ERROR,
                        f"the outcome of '{exc.instance}' is unknown; reconcile it to continue",
                        False,
                        0,
                    )
                    record_event(
                        record, workflow.now().timestamp(), exc.instance, "needs_reconciliation"
                    )
                    await workflow.wait_condition(
                        lambda: record.status is not RunStatus.NEEDS_RECONCILIATION
                    )
                    await self._settle()
                except AuthorizationLapsed as exc:
                    record.status = RunStatus.FAILED
                    record.error = {
                        **error_dict(CanonicalError.NOT_AUTHORIZED, str(exc), False, 0),
                        "reason": "authorization_lapsed",
                    }
                    record_event(record, workflow.now().timestamp(), "", "authorization_lapsed")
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
                    record_event(record, workflow.now().timestamp(), "", "timed_out")
        except asyncio.CancelledError:
            rules.apply_cancel(record, workflow.now().timestamp())
        if saver is not None:
            self.state_done = True  # the saver finishes the save it's on, then stops
            with contextlib.suppress(asyncio.CancelledError):  # a cancelled run cancels it
                await saver
            await self._save_state(record)  # the outcome, before anyone is told of it
        await self._record_finished(record)
        await notify(
            record,
            "run.finished",
            private={"output": record.output, "error": record.error},
        )
        await self._release_sandbox(record)
        return _as_dict(record)

    async def _keep_state(self, record: ExecutionRecord) -> None:
        """Save the read model each time it changes (#239), for as long as the run runs."""
        while True:
            await workflow.wait_condition(
                lambda: self.state_done or read_model(record) != self.saved_state
            )
            if self.state_done:
                return
            if not await self._save_state(record):
                with contextlib.suppress(asyncio.TimeoutError):  # the database is away
                    await workflow.wait_condition(lambda: self.state_done, timeout=5)

    async def _save_state(self, record: ExecutionRecord) -> bool:
        model = read_model(record)
        if model == self.saved_state:
            return True
        self.state_seq += 1
        try:
            # An ordinary activity: it survives the workflow leaving the worker's cache,
            # which cancels a local one in flight.
            await workflow.execute_activity(
                "agent.run_state",
                RunState(record.tenant_id or "", record.execution_id, self.state_seq, model),
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),  # idempotent
            )
        except ActivityError:
            workflow.logger.warning("couldn't save the run's state; reads may lag")
            return False
        self.saved_state = model
        return True

    async def _record_finished(self, record: ExecutionRecord) -> None:
        """The runs index learns how the run ended (ADR 0012 §4, #139). Best effort: the
        gateway also records what it observes."""
        if record.tenant_id is None or not workflow.patched(RUN_FINISHED_PATCH):
            return
        error = record.error or {}
        reason = error.get("reason") or error.get("code")
        if record.status is RunStatus.CANCELLED:
            reason = "cancelled"
        try:
            await workflow.execute_activity(
                "agent.run_finished",
                RunFinished(record.tenant_id, record.execution_id, record.status.value, reason),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),  # idempotent
            )
        except ActivityError:
            workflow.logger.warning("couldn't record the run's outcome in the runs index")

    async def _release_sandbox(self, record: ExecutionRecord) -> None:
        """The run is over: its sandbox can go (ADR 0010 §7, #115). Best effort, since the
        launcher's idle timeout collects it anyway."""
        if not record.package or record.tenant_id is None:
            return
        if not workflow.patched(SANDBOX_RELEASE_PATCH):
            return
        try:
            await workflow.execute_activity(
                "agent.release_sandbox",
                ReleaseRequest(record.tenant_id, record.execution_id),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),  # idempotent
            )
        except ActivityError:
            workflow.logger.warning("couldn't release the run's sandbox; it will be collected")

    async def _settle(self) -> None:
        """Bring the operation journal in line with an operator's reconciliation (§10)."""
        settlement, self.settlement = self.settlement, None
        if settlement is None or not workflow.patched(OPERATION_JOURNAL_PATCH):
            return
        await workflow.execute_activity(
            "agent.settle_operation",
            settlement,
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=10),  # idempotent: safe to retry
        )

    # --- queries ------------------------------------------------------------------

    @workflow.query(name="record")
    def get_record(self) -> dict[str, Any] | None:
        return _as_dict(self.record) if self.record is not None else None

    # --- updates (validated with the shared rules, then applied) --------------------

    def _require_record(self) -> ExecutionRecord:
        if self.record is None:
            raise ApplicationError("the run has not started yet", type="SignalRejected")
        return self.record

    @workflow.update(name="approve")
    async def approve(self, req: ApproveRequest) -> dict[str, Any]:
        record = self._require_record()
        _rejecting(
            rules.apply_approval, record, req.instance, workflow.now().timestamp(), **_approval(req)
        )
        return _as_dict(record)

    @approve.validator
    def _validate_approve(self, req: ApproveRequest) -> None:
        trial = copy.deepcopy(self._require_record())
        _rejecting(
            rules.apply_approval, trial, req.instance, workflow.now().timestamp(), **_approval(req)
        )

    @workflow.update(name="signal")
    async def deliver_signal(self, req: SignalRequest) -> dict[str, Any]:
        record = self._require_record()
        _rejecting(
            rules.apply_signal,
            self.spec,
            record,
            req.instance,
            workflow.now().timestamp(),
            **_signal(req),
        )
        return _as_dict(record)

    @deliver_signal.validator
    def _validate_signal(self, req: SignalRequest) -> None:
        trial = copy.deepcopy(self._require_record())
        _rejecting(
            rules.apply_signal,
            self.spec,
            trial,
            req.instance,
            workflow.now().timestamp(),
            **_signal(req),
        )

    @workflow.update(name="reconcile")
    async def reconcile(self, req: ReconcileRequest) -> dict[str, Any]:
        record = self._require_record()
        operation = record.journal.get(req.instance, {}).get("operation_id")
        _rejecting(
            rules.apply_reconcile,
            record,
            req.instance,
            workflow.now().timestamp(),
            **_reconcile(req),
        )
        if operation:
            self.settlement = SettleRequest(
                operation, req.succeeded, req.output, req.error_code, record.tenant_id
            )
        return _as_dict(record)

    @reconcile.validator
    def _validate_reconcile(self, req: ReconcileRequest) -> None:
        trial = copy.deepcopy(self._require_record())
        _rejecting(
            rules.apply_reconcile,
            trial,
            req.instance,
            workflow.now().timestamp(),
            **_reconcile(req),
        )


def _approval(req: ApproveRequest) -> dict[str, Any]:
    return {
        "token": req.token,
        "decision": req.decision,
        "approver": req.approver,
        "role": req.role,
        "payload_hash": req.payload_hash,
    }


def _signal(req: SignalRequest) -> dict[str, Any]:
    return {"token": req.token, "signal": req.signal, "payload": req.payload}


def _reconcile(req: ReconcileRequest) -> dict[str, Any]:
    return {
        "succeeded": req.succeeded,
        "output": req.output,
        "error_code": CanonicalError(req.error_code),
    }


def _rejecting(fn: Any, *args: Any, **kwargs: Any) -> None:
    """Run a rule; turn its SignalRejected into an error the caller receives."""
    try:
        fn(*args, **kwargs)
    except SignalRejected as exc:
        raise ApplicationError(str(exc), type="SignalRejected", non_retryable=True) from None


# --- webhooks (ADR 0012 §7, #142) ---------------------------------------------------------


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    from datetime import UTC, datetime

    return datetime.fromtimestamp(epoch, UTC).isoformat()


def _reason(record: ExecutionRecord) -> str | None:
    if record.status is RunStatus.CANCELLED:
        return "cancelled"
    if record.status is RunStatus.FAILED:
        error = record.error or {}
        return error.get("reason") or error.get("code")
    return None


async def notify(
    record: ExecutionRecord,
    event_type: str,
    *,
    instance: str | None = None,
    data: dict[str, Any] | None = None,
    private: dict[str, Any] | None = None,
) -> None:
    """Tell the tenant's webhooks: record the event for each, then start a durable
    delivery for each, which outlives the run. Best effort for the run: a webhook that
    can't be recorded never fails it."""
    if record.tenant_id is None or not workflow.patched(WEBHOOKS_PATCH):
        return
    event_id = f"{record.execution_id}:{event_type}" + (f":{instance}" if instance else "")
    event = WebhookEvent(
        tenant_id=record.tenant_id,
        event_id=event_id,
        event_type=event_type,
        execution_id=record.execution_id,
        created_at=workflow.now().isoformat(),
        data={
            "run_id": record.execution_id,
            "agent_id": record.agent_id,
            "agent_version": record.agent_version,
            "status": record.status.value,
            "reason": _reason(record),
            **(data or {}),
        },
        private={k: v for k, v in (private or {}).items() if v is not None},
    )
    try:
        recorded = await workflow.execute_activity(
            "agent.webhook_events",
            event,
            result_type=dict,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=5),
        )
    except ActivityError:
        workflow.logger.warning("couldn't record webhook event %s", event_id)
        return
    for delivery in recorded["deliveries"]:
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                WebhookDeliveryWorkflow.run,
                DeliveryRef(record.tenant_id, delivery, recorded["backoff_seconds"]),
                id=scoped_id("whd", record.tenant_id, delivery),
                parent_close_policy=ParentClosePolicy.ABANDON,
            )


@dataclass
class DeliveryRef:
    tenant_id: str
    delivery_id: str
    backoff_seconds: float = 30.0  # before the second attempt; doubling, an hour at most


@workflow.defn(name="WebhookDelivery")
class WebhookDeliveryWorkflow:
    """One event to one destination: bounded attempts with durable backoff, each
    checked and signed afresh; then delivered, or given up on (and logged)."""

    @workflow.run
    async def run(self, ref: DeliveryRef) -> dict[str, Any]:
        outcome: dict[str, Any] = {}
        for attempt in range(1, WEBHOOK_ATTEMPTS + 1):
            outcome = await workflow.execute_activity(
                "agent.deliver_webhook",
                DeliveryAttempt(ref.tenant_id, ref.delivery_id, attempt),
                result_type=dict,
                start_to_close_timeout=timedelta(seconds=60),
                retry_policy=RetryPolicy(maximum_attempts=3),  # the worker's own trouble
            )
            if outcome.get("delivered"):
                return {**outcome, "attempts": attempt}
            if attempt < WEBHOOK_ATTEMPTS:
                wait = min(ref.backoff_seconds * 2 ** (attempt - 1), 3600)
                await workflow.sleep(timedelta(seconds=wait))
        await workflow.execute_activity(
            "agent.webhook_given_up",
            DeliveryAttempt(ref.tenant_id, ref.delivery_id, WEBHOOK_ATTEMPTS),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=5),
        )
        return {**outcome, "attempts": WEBHOOK_ATTEMPTS, "given_up": True}
