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
from dataclasses import dataclass
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from agent_engine import ConnectorCall, EmitCall, ModelCall, NodeError, StepResult
from agent_engine.operations import operation_id, request_hash
from agent_spec import CanonicalError

from .journal import Operation, OperationJournal, OperationStatus

NODE_ERROR = "NodeError"
UNCERTAIN = "UncertainOutcome"


@dataclass
class SettleRequest:
    """An operator's reconciliation of an uncertain operation (workflow -> journal)."""

    operation_id: str
    succeeded: bool
    output: Any = None
    error_code: str = CanonicalError.CONNECTOR_ERROR.value
    tenant_id: str | None = None  # the run's tenant (#76)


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
    ) -> None:
        self.models = models
        self.connectors = connectors
        self.emitter = emitter
        self.journal = journal
        self.platform = platform  # PlatformActions: memory and knowledge (#81)

    @activity.defn(name="agent.model")
    def run_model(self, call: ModelCall) -> StepResult:
        return _run(self.models, call, CanonicalError.MODEL_PROVIDER_ERROR, "model")

    @activity.defn(name="agent.connector")
    async def run_connector(self, call: ConnectorCall) -> StepResult:
        if call.platform is not None:  # built-in memory and knowledge actions
            return await self._platform(call)
        if self.journal is None or not call.side_effects:
            return await asyncio.to_thread(
                _run, self.connectors, call, CanonicalError.CONNECTOR_ERROR, "connector"
            )
        return await self._journaled(call)

    async def _platform(self, call: ConnectorCall) -> StepResult:
        try:
            if self.platform is None:
                raise NodeError(
                    CanonicalError.CONNECTOR_ERROR, "no platform actions configured on this worker"
                )
            return await self.platform.run(call)
        except NodeError as err:
            raise ApplicationError(
                err.message, err.code.value, type=NODE_ERROR, non_retryable=True
            ) from None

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
            result = await asyncio.to_thread(self.connectors.run, call)
        except NodeError as err:  # the provider definitively said no
            await self.journal.transition(
                op.operation_id,
                OperationStatus.SUBMITTED,
                OperationStatus.FAILED,
                tenant_id=tenant,
                error={"code": err.code.value, "message": err.message},
            )
            raise ApplicationError(
                err.message, err.code.value, type=NODE_ERROR, non_retryable=True
            ) from None
        except Exception:
            # The provider may or may not have acted. Record that, and stop.
            await self.journal.transition(
                op.operation_id,
                OperationStatus.SUBMITTED,
                OperationStatus.UNCERTAIN,
                tenant_id=tenant,
            )
            raise _uncertain(op.operation_id) from None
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

    @activity.defn(name="agent.emit")
    def run_emit(self, call: EmitCall) -> StepResult:
        return _run(self.emitter, call, CanonicalError.INTERNAL_ERROR, "emit")

    def all(self) -> list[Any]:
        return [self.run_model, self.run_connector, self.run_emit, self.settle_operation]


def _uncertain(operation: str) -> ApplicationError:
    return ApplicationError(
        f"the outcome of operation {operation} is unknown; reconcile it before continuing",
        operation,
        type=UNCERTAIN,
        non_retryable=True,
    )


def _run(executor: Any, call: Any, missing: CanonicalError, kind: str) -> StepResult:
    try:
        if executor is None:
            raise NodeError(missing, f"no {kind} executor configured on this worker")
        return executor.run(call)
    except NodeError as err:
        raise ApplicationError(
            err.message, err.code.value, type=NODE_ERROR, non_retryable=True
        ) from None
