"""Activities: the only place a Temporal worker touches models, connectors and emit targets.

Each activity runs one attempt of one call. Retries, budgets and journaling stay
in the workflow (the shared interpreter), so a call behaves exactly as it does
in memory. A definitive provider error (`NodeError`) crosses the activity
boundary as an `ApplicationError` of type `NodeError` and is turned back into a
`NodeError` inside the workflow.

Side-effecting connector calls go through the operation journal (§10) when the
worker has one: the journal is checked before the provider is called, the intent
is recorded before dispatch, and the outcome after. A previous attempt that never
recorded its outcome is reported as `UncertainOutcome`, never retried blindly.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from agent_engine import ConnectorCall, EmitCall, ModelCall, NodeError, StepResult
from agent_engine.operations import operation_id, request_hash
from agent_engine.rates import model_cost
from agent_spec import CanonicalError
from agent_telemetry import annotate

from .journal import Operation, OperationJournal, OperationStatus
from .run_state import RunState, encode_state
from .trigger_poll import Poller, PollRequest, PollResult

NODE_ERROR = "NodeError"
UNCERTAIN = "UncertainOutcome"
REFUSED = "AuthorizationRefused"  # the recheck refused to renew the run's authorisation


@dataclass
class SettleRequest:
    """An operator's reconciliation of an uncertain operation (workflow -> journal)."""

    operation_id: str
    succeeded: bool
    output: Any = None
    error_code: str = CanonicalError.CONNECTOR_ERROR.value
    tenant_id: str | None = None  # the run's tenant (#76)


@dataclass
class WebhookEvent:
    """An event for the tenant's webhooks (ADR 0012 §7, #142). `private` (the output,
    error details, an approval's payload) goes only to webhooks that asked for it."""

    tenant_id: str
    event_id: str
    event_type: str
    execution_id: str
    created_at: str
    data: dict[str, Any]
    private: dict[str, Any]


@dataclass
class DeliveryAttempt:
    tenant_id: str
    delivery_id: str
    attempt: int


@dataclass
class ReauthorizeRequest:
    """The run's authorisation expired: recheck it before the next connector call (#26)."""

    context: dict[str, Any]


@dataclass
class RunFinished:
    """How a run ended, for the runs index (ADR 0012 §4, #139)."""

    tenant_id: str
    execution_id: str
    status: str
    reason: str | None


@dataclass
class ReleaseRequest:
    """The run ended: its sandbox can go (ADR 0010 §7, #115)."""

    tenant_id: str
    execution_id: str


class AgentActivities:
    """Binds executors to activities. Pass any objects with a `run(call) -> StepResult`."""

    def __init__(
        self,
        *,
        models: Any = None,
        connectors: Any = None,
        emitter: Any = None,
        journal: OperationJournal | None = None,
        platform: Any = None,
        sandboxes: Any = None,
        ledger: Any = None,
        limits: Any = None,
        runs: Any = None,
        authorizer: Any = None,
        webhooks: Any = None,
        pushes: Any = None,
    ) -> None:
        self.webhooks = webhooks  # webhooks.WebhookDeliveries (#142)
        self.pushes = pushes  # a2a_push.PushDeliveries: A2A push notifications (#214)
        self.authorizer = authorizer  # authorization.Reauthorizer: rechecks runs (#141)
        self.runs = runs  # platform_db.runs.RunIndex: what list_runs searches (#139)
        self.sandboxes = sandboxes  # SandboxLauncher, when pieces run in sandboxes (#115)
        self.models = models
        self.connectors = connectors
        self.emitter = emitter
        self.journal = journal
        self.platform = platform  # PlatformActions: memory and knowledge (#81)
        # platform_db.ledger.Ledger: each billable call is held, then settled (#127)
        self.ledger = ledger
        # platform_db.limits.ProviderLimits: providers' rate and concurrency (#129)
        self.limits = limits

    @activity.defn(name="agent.model")
    async def run_model(self, call: ModelCall) -> StepResult:
        _trace(call, model__provider=call.provider, model__id=call.model_id)
        result = await _traced(self._run_model(call))
        annotate(model__tokens=result.tokens, cost__credits=result.cost_credits)
        return result

    async def _run_model(self, call: ModelCall) -> StepResult:
        try:
            if self.models is None:
                missing = "no model executor configured on this worker"
                raise NodeError(CanonicalError.MODEL_PROVIDER_ERROR, missing)
            lease = await self._provider_slot(call)
            try:
                return await self._billed(call, "model", lambda: _call(self.models, call))
            finally:
                if lease is not None:
                    await self.limits.release(lease)
        except NodeError as err:
            raise _node_error(err) from None

    async def _provider_slot(self, call: ModelCall) -> Any:
        """A slot under the provider's shared limits, taken before anything is held or
        sent. Over a limit: rate_limited, with when to come back (#129)."""
        if self.limits is None:
            return None
        from platform_db.limits import RateLimited

        try:
            return await self.limits.acquire(call.provider)
        except RateLimited as exc:
            raise NodeError(
                CanonicalError.RATE_LIMITED, str(exc), retry_after=exc.retry_after
            ) from None

    @activity.defn(name="agent.connector")
    async def run_connector(self, call: ConnectorCall) -> StepResult:
        _trace(
            call,
            connector__id=call.connector_id,
            connector__action=call.action,
            connector__side_effects=call.side_effects,
        )
        return await _traced(self._run_connector(call))

    async def _run_connector(self, call: ConnectorCall) -> StepResult:
        if call.platform is not None:  # built-in memory and knowledge actions
            return await self._platform(call)
        if self.journal is None or not call.side_effects:
            try:
                if self.connectors is None:
                    missing = "no connector executor on this worker"
                    raise NodeError(CanonicalError.CONNECTOR_ERROR, missing)
                return await self._billed(call, "connector", lambda: _call(self.connectors, call))
            except NodeError as err:
                raise _node_error(err) from None
        return await self._journaled(call)

    async def _platform(self, call: ConnectorCall) -> StepResult:
        try:
            if self.platform is None:
                raise NodeError(
                    CanonicalError.CONNECTOR_ERROR, "no platform actions configured on this worker"
                )
            return await self.platform.run(call)
        except NodeError as err:
            raise _node_error(err) from None

    async def _journaled(self, call: ConnectorCall) -> StepResult:
        assert self.journal is not None  # noqa: S101 - checked by the caller
        req = request_hash(call.connector, call.action, call.input)
        op = await self.journal.begin(
            Operation(
                operation_id=operation_id(call.execution_id, call.instance, req),
                execution_id=call.execution_id,
                instance=call.instance,
                node_id=call.node_id,
                connector=call.connector,
                action=call.action,
                idempotency_key=call.idempotency_key,
                request_hash=req,
                tenant_id=call.tenant_id,
                principal_id=call.principal_id,
            )
        )
        tenant = op.tenant_id
        if op.status is OperationStatus.CONFIRMED:  # done before: return it, don't resend
            return StepResult(op.response)
        if op.status is OperationStatus.FAILED and op.error:
            raise ApplicationError(
                op.error.get("message", "failed"),
                op.error["code"],
                type=NODE_ERROR,
                non_retryable=True,
            )
        if op.status is OperationStatus.SUBMITTED:  # an earlier attempt never came back
            await self.journal.transition(
                op.operation_id, op.status, OperationStatus.UNCERTAIN, tenant_id=tenant
            )
            raise _uncertain(op.operation_id)
        if op.status is not OperationStatus.PREPARED:  # uncertain, reconciling, manual review
            raise _uncertain(op.operation_id)

        op = await self.journal.transition(
            op.operation_id,
            OperationStatus.PREPARED,
            OperationStatus.SUBMITTED,
            tenant_id=tenant,
            attempts=op.attempts + 1,
        )
        try:
            result = await self._billed(call, "connector", lambda: _call(self.connectors, call))
        except NodeError as err:  # the provider definitively said no
            await self.journal.transition(
                op.operation_id,
                OperationStatus.SUBMITTED,
                OperationStatus.FAILED,
                tenant_id=tenant,
                error={"code": err.code.value, "message": err.message},
            )
            raise _node_error(err) from None
        except Exception:
            # The provider may or may not have acted. Record that, and stop.
            await self.journal.transition(
                op.operation_id,
                OperationStatus.SUBMITTED,
                OperationStatus.UNCERTAIN,
                tenant_id=tenant,
            )
            raise _uncertain(op.operation_id) from None
        except asyncio.CancelledError:
            # Cut off mid-call: the run was cancelled, or its worker is stopping (#254).
            # The provider may have acted, so it's uncertain, recorded before this
            # activity ends (shielded: a second cancel can't skip it). Never resent.
            await asyncio.shield(
                self.journal.transition(
                    op.operation_id,
                    OperationStatus.SUBMITTED,
                    OperationStatus.UNCERTAIN,
                    tenant_id=tenant,
                )
            )
            raise
        reference = result.output.get("id") if isinstance(result.output, dict) else None
        await self.journal.transition(
            op.operation_id,
            OperationStatus.SUBMITTED,
            OperationStatus.CONFIRMED,
            tenant_id=tenant,
            response=result.output,
            provider_reference=str(reference) if reference else None,
        )
        return result

    async def _billed(self, call: Any, kind: str, attempt: Any) -> StepResult:
        """Hold the call's maximum cost on the tenant's account, make the call, then
        settle what it cost (ADR 0011 §4, #127). Without a ledger, a rate card or a
        tenant (development), the call just runs.

        * No hold, no call: an account that can't cover the maximum is
          `budget_exceeded`, and nothing is sent.
        * The provider charged: the actual cost is settled, and the rest released.
        * It definitely didn't (refused before running): the hold is released.
        * Nobody knows (a timeout, a crash): the full hold stays pending, never zero.
        """
        from dataclasses import replace

        billing = getattr(call, "billing", None)

        async def priced() -> StepResult:
            result = await attempt()
            if billing and kind == "connector":  # a connector call costs its per-call price
                result = replace(result, cost_credits=float(billing.get("per_call", 0)))
            return result

        if self.ledger is None or not billing or not call.tenant_id:
            return await priced()  # the run's own budget still counts it

        from platform_db.ledger import InsufficientCredits, Operation

        operation = Operation(
            operation_id=f"{call.execution_id}/{call.instance}/{call.attempt}",
            kind=kind,
            execution_id=call.execution_id,
            agent_id=billing.get("agent_id"),
            agent_version=billing.get("agent_version"),
            node_id=call.node_id,
            attempt=call.attempt,
        )
        tenant = call.tenant_id
        try:
            await self.ledger.reserve(tenant, operation, Decimal(str(billing["max_cost"])))
        except InsufficientCredits as exc:
            raise NodeError(CanonicalError.BUDGET_EXCEEDED, str(exc)) from None
        try:
            result = await priced()
        except NodeError as err:
            charged = getattr(err, "charged", "no")
            usage = getattr(err, "usage", None) or {}
            if charged == "yes":
                cost = model_cost(
                    billing, usage.get("input_tokens", 0), usage.get("output_tokens", 0)
                )
                await self.ledger.settle(
                    tenant, operation.operation_id, _usage(operation.operation_id, cost, usage)
                )
            elif charged == "unknown":
                await self.ledger.mark_pending(tenant, operation.operation_id)
            else:
                await self.ledger.release(tenant, operation.operation_id)
            raise
        except BaseException:
            await self.ledger.mark_pending(tenant, operation.operation_id)
            raise
        usage = dict(result.usage or {})
        await self.ledger.settle(
            tenant,
            operation.operation_id,
            _usage(result.event_id or operation.operation_id, result.cost_credits, usage),
        )
        return result

    @activity.defn(name="agent.settle_operation")
    async def settle_operation(self, req: SettleRequest) -> None:
        """Record an operator's reconciliation (uncertain -> reconciling -> confirmed | failed)."""
        if self.journal is None:
            return
        tenant = req.tenant_id
        op = await self.journal.get(req.operation_id, tenant_id=tenant)
        if op is None or op.status in (OperationStatus.CONFIRMED, OperationStatus.FAILED):
            return  # nothing journaled for it, or already settled (a retried activity)
        if op.status in (OperationStatus.UNCERTAIN, OperationStatus.MANUAL_REVIEW):
            op = await self.journal.transition(
                op.operation_id, op.status, OperationStatus.RECONCILING, tenant_id=tenant
            )
        if req.succeeded:
            await self.journal.transition(
                op.operation_id,
                OperationStatus.RECONCILING,
                OperationStatus.CONFIRMED,
                tenant_id=tenant,
                response=req.output,
            )
        else:
            await self.journal.transition(
                op.operation_id,
                OperationStatus.RECONCILING,
                OperationStatus.FAILED,
                tenant_id=tenant,
                error={"code": req.error_code, "message": "failed (reconciled by an operator)"},
            )

    @activity.defn(name="agent.reauthorize")
    async def reauthorize(self, req: ReauthorizeRequest) -> float:
        """The run's renewed `authorized_until`, after a recheck; never renewed blindly."""
        from .authorization import Refused

        if self.authorizer is None:
            raise ApplicationError(
                "this worker can't recheck a run's authorisation", type=REFUSED, non_retryable=True
            )
        try:
            return await self.authorizer.recheck(req.context)
        except Refused as exc:
            raise ApplicationError(str(exc), type=REFUSED, non_retryable=True) from None

    @activity.defn(name="agent.webhook_events")
    async def webhook_events(self, event: WebhookEvent) -> dict[str, Any]:
        """Record the event for every webhook that wants it: their delivery IDs, and the
        backoff the deliveries use (recorded here, so replays use the same)."""
        deliveries: list[str] = []
        if self.webhooks is not None:
            deliveries += await self.webhooks.record(
                event.tenant_id,
                event_id=event.event_id,
                event_type=event.event_type,
                execution_id=event.execution_id,
                created_at=event.created_at,
                data=event.data,
                private=event.private,
            )
        if self.pushes is not None:
            # A2A push configs of this run (#214): delivered the same way, durably. Only
            # the run's own events (an emit is the agent's, for the tenant's webhooks).
            deliveries += await self.pushes.record(
                event.tenant_id,
                event_id=event.event_id,
                event_type=event.event_type,
                execution_id=event.execution_id,
                created_at=event.created_at,
                data=event.data,
            )
        sender = self.webhooks or self.pushes
        backoff = sender.backoff_seconds if sender is not None else 30.0
        return {"deliveries": deliveries, "backoff_seconds": backoff}

    @activity.defn(name="agent.deliver_webhook")
    async def deliver_webhook(self, req: DeliveryAttempt) -> dict[str, Any]:
        """One attempt, checked and signed; the outcome, never an exception for a
        receiver's failure (the delivery workflow decides when to try again)."""
        from .a2a_push import is_push

        sender = self.pushes if is_push(req.delivery_id) else self.webhooks
        if sender is None:
            return {"delivered": False, "status": None, "error": "this worker sends no webhooks"}
        outcome = await sender.attempt(req.tenant_id, req.delivery_id, req.attempt)
        return {"delivered": outcome.delivered, "status": outcome.status, "error": outcome.error}

    @activity.defn(name="agent.webhook_given_up")
    async def webhook_given_up(self, req: DeliveryAttempt) -> None:
        from .a2a_push import is_push

        sender = self.pushes if is_push(req.delivery_id) else self.webhooks
        if sender is not None:
            await sender.give_up(req.tenant_id, req.delivery_id)

    @activity.defn(name="agent.run_finished")
    async def run_finished(self, req: RunFinished) -> None:
        """Record the run's outcome in the runs index. Idempotent."""
        if self.runs is None:
            return
        await self.runs.finished(req.tenant_id, req.execution_id, req.status, req.reason)

    @activity.defn(name="agent.run_state")
    async def run_state(self, req: RunState) -> bool:
        """Save the run's read model where the gateway reads it (#239), encrypted as the
        run's payloads are. Idempotent, and never undoes a later save."""
        if self.runs is None:
            return False
        info = activity.info()
        data = await encode_state(
            activity.client().data_converter, info.workflow_namespace, req.execution_id, req.state
        )
        # The status keeps the runs list current; the reason comes with agent.run_finished.
        return await self.runs.save_state(
            req.tenant_id, req.execution_id, req.seq, data, req.state["status"]
        )

    @activity.defn(name="agent.trigger_poll")
    async def trigger_poll(self, req: PollRequest) -> PollResult:
        """A Gmail trigger's poll (ADR 0018 §5, #242): here, where the connection's
        secrets and the sandboxes are. A connector's refusal fails it for good: the
        firing counts it, and asks again at the next poll."""
        if self.connectors is None:
            raise _node_error(
                NodeError(CanonicalError.CONNECTOR_ERROR, "no connector executor on this worker")
            )
        try:
            return await Poller(self.connectors, self.sandboxes).poll(req)
        except NodeError as err:
            raise _node_error(err) from None

    @activity.defn(name="agent.release_sandbox")
    async def release_sandbox(self, req: ReleaseRequest) -> None:
        """Destroy the run's sandbox. Idempotent; the launcher collects it anyway."""
        if self.sandboxes is None:
            return
        try:
            await self.sandboxes.release(req.tenant_id, req.execution_id)
        except NodeError as err:
            raise ApplicationError(err.message) from None  # retried by its policy

    @activity.defn(name="agent.emit")
    def run_emit(self, call: EmitCall) -> StepResult:
        return _run(self.emitter, call, CanonicalError.INTERNAL_ERROR, "emit")

    def all(self) -> list[Any]:
        return [
            self.run_model,
            self.run_connector,
            self.run_emit,
            self.settle_operation,
            self.run_finished,
            self.run_state,
            self.trigger_poll,
            self.reauthorize,
            self.webhook_events,
            self.deliver_webhook,
            self.webhook_given_up,
            self.release_sandbox,
        ]


def _usage(key: str, cost: float, usage: dict[str, Any]) -> Any:
    from platform_db.ledger import Usage

    return Usage(
        key=key,
        cost=Decimal(str(cost)),
        provider=usage.get("provider"),
        model_id=usage.get("model_id"),
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        estimated=bool(usage.get("estimated")),
    )


def _node_error(err: NodeError) -> ApplicationError:
    """A definitive failure, across the activity boundary: its code and any Retry-After."""
    details: list[Any] = [err.code.value]
    if err.retry_after is not None:
        details.append(float(err.retry_after))
    return ApplicationError(err.message, *details, type=NODE_ERROR, non_retryable=True)


def _uncertain(operation: str) -> ApplicationError:
    return ApplicationError(
        f"the outcome of operation {operation} is unknown; reconcile it before continuing",
        operation,
        type=UNCERTAIN,
        non_retryable=True,
    )


async def _call(executor: Any, call: Any) -> StepResult:
    """Executors may be plain (run in a thread) or async (awaited)."""
    if inspect.iscoroutinefunction(executor.run):
        return await executor.run(call)
    return await asyncio.to_thread(executor.run, call)


def _run(executor: Any, call: Any, missing: CanonicalError, kind: str) -> StepResult:
    try:
        if executor is None:
            raise NodeError(missing, f"no {kind} executor configured on this worker")
        return executor.run(call)
    except NodeError as err:
        raise _node_error(err) from None


# --- tracing (#38) ------------------------------------------------------------------------


def _trace(call: Any, **extra: Any) -> None:
    """The run's correlation IDs on the activity's span (Temporal's interceptor makes it)."""
    billing = getattr(call, "billing", None) or {}
    annotate(
        tenant__id=call.tenant_id,
        execution__id=call.execution_id,
        agent__id=billing.get("agent_id"),
        agent__version=billing.get("agent_version"),
        node__id=call.node_id,
        node__instance=call.instance,
        attempt=call.attempt,
        **extra,
    )


async def _traced(step: Any) -> StepResult:
    """The call's outcome on its span: succeeded, or the failure's canonical code."""
    try:
        result = await step
    except ApplicationError as exc:
        details = list(exc.details or ())
        annotate(outcome="failed", error__code=details[0] if details else exc.type)
        raise
    except Exception as exc:
        annotate(outcome="failed", error__code=type(exc).__name__)
        raise
    annotate(outcome="succeeded")
    return result
