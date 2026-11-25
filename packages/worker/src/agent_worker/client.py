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
from collections.abc import Awaitable, Callable
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonValidationError
from temporalio.client import (
    Client,
    WorkflowHandle,
    WorkflowUpdateFailedError,
)
from temporalio.common import (
    SearchAttributeKey,
    SearchAttributePair,
    TypedSearchAttributes,
    WorkflowIDConflictPolicy,
    WorkflowIDReusePolicy,
)
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from agent_engine import ExecutionRecord, RunContext, RunStatus
from agent_engine.errors import (
    ConnectionRequired,
    ExecutionNotFound,
    InputNotValid,
    SignalRejected,
    SpecNotValid,
    WorkerUnavailable,
)
from agent_spec import AgentSpec, CanonicalError
from agent_spec.catalog import Catalog
from agent_spec.validation import validate

from .connectors import check_bindings
from .ids import scoped_id
from .workflow import (
    AgentRunWorkflow,
    ApproveRequest,
    ReconcileRequest,
    RunInput,
    SignalRequest,
)

QUERY_SECONDS = 5.0  # how long a question about a run waits for a worker to answer
DEFAULT_TASK_QUEUE = "agents-standard"  # one queue per runtime class (ADR 0005)

# The only identity Temporal sees in the clear (ADR 0005 rule 6): the tenant ID, so
# operators can filter runs by tenant. Principals and data stay in encrypted payloads.
# Register it once per namespace (deploy/compose does this for `dev`).
TENANT_ID = SearchAttributeKey.for_keyword("AgentTenantId")


async def register_search_attributes(client: Client, namespace: str | None = None) -> None:
    """Register `AgentTenantId` in a namespace (idempotent). Needs operator access."""
    from temporalio.api.enums.v1 import IndexedValueType
    from temporalio.api.operatorservice.v1 import AddSearchAttributesRequest

    try:
        await client.operator_service.add_search_attributes(
            AddSearchAttributesRequest(
                namespace=namespace or client.namespace,
                search_attributes={TENANT_ID.name: IndexedValueType.INDEXED_VALUE_TYPE_KEYWORD},
            )
        )
    except RPCError as exc:
        if "already" not in str(exc).lower():
            raise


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
        context: RunContext | None = None,
        catalog: Catalog | None = None,
        connections: Any = None,
        package: str | None = None,
        settle_timeout: float = 15.0,
        rate_card: Any = None,  # agent_engine.rates.RateCard: what calls cost (#127)
        plan_limits: dict[str, Any] | None = None,  # the tenant's plan: only tightens (#140)
    ) -> None:
        """`context` is the trusted envelope (#76): runs this engine starts belong to its
        tenant and principal, and other tenants' runs are invisible to it.
        `catalog` is the connector catalog the spec is checked against (ADR 0009);
        production engines always pass it. With `connections` (a ConnectionService),
        each run's connection bindings are checked at admission (acceptance #22).
        `package` is set by `from_package`: the verified package `spec` came from.
        """
        from agent_engine.plans import tighten

        report = validate(spec, catalog)
        if not report.ok:
            details = "; ".join(str(i) for i in report.errors[:5])
            raise SpecNotValid(f"spec {spec.id}@{spec.version} is not valid: {details}")
        if rate_card is not None:
            unpriced = rate_card.unpriced(spec)
            if unpriced:
                raise SpecNotValid(f"the rate card has no price for {', '.join(unpriced)}")
        self.rate_card = rate_card
        self.client = client
        # Runs execute under the lower of the spec's limits and the plan's.
        spec = tighten(spec, plan_limits)
        self.spec = spec
        self.task_queue = task_queue
        self.context = context
        self.connections = connections
        self.package = package
        # How long start/approve/signal wait for a run to settle. Real model calls
        # can take tens of seconds on modest hardware.
        self.settle_timeout = settle_timeout
        self._new_id = new_id or self._default_id
        self._spec_doc = json.loads(spec.model_dump_json(exclude_none=True))
        self._input_validator = Draft202012Validator(spec.contract.input)

    @classmethod
    async def from_package(
        cls,
        client: Client,
        package: str,
        *,
        public_key: str,
        registry: Any = None,  # agent_packaging.Registry for the package's host
        cosign: Any = None,  # agent_packaging.Cosign
        **kwargs: Any,
    ) -> TemporalEngine:
        """An engine for a verified agent package (ADR 0010 §1-2, #115).

        The package is checked first: signed by `public_key`, by digest, and whole. Its
        runs execute the spec inside it, never a copy from elsewhere, and record its
        digest. Raises SpecNotValid if the package isn't verified.
        """
        from agent_packaging import (
            Cosign,
            ImageRef,
            PackagingError,
            Registry,
            RegistryError,
            SignatureError,
            tools,
            verified_package,
        )
        from agent_spec import parse_spec

        try:
            ref = ImageRef.parse(package)
        except ValueError as exc:
            raise SpecNotValid(f"not a package reference: {exc}") from None
        if ref.digest is None:
            raise SpecNotValid("a package is run by digest only")
        cosign = cosign or Cosign(tools.cosign())
        registry = registry or Registry(ref.host)
        try:
            opened = await asyncio.to_thread(verified_package, registry, ref, cosign, public_key)
        except (SignatureError, PackagingError, RegistryError) as exc:
            raise SpecNotValid(f"the package isn't verified: {exc}") from None
        return cls(client, parse_spec(opened.spec), package=str(ref), **kwargs)

    def execution_id_for(self, idempotency_key: str) -> str:
        """A stable execution ID per tenant, agent version and idempotency key (#14).

        The tenant is part of it, so two tenants using the same key get two runs.
        """
        scope = f"{self._tenant}:" if self._tenant else ""
        digest = hashlib.sha256(
            f"{scope}{self.spec.id}@{self.spec.version}:{idempotency_key}".encode()
        ).hexdigest()
        return self._id(digest[:32])

    def _default_id(self) -> str:
        return self._id(uuid.uuid4().hex)

    def _id(self, unique: str) -> str:
        """Tenant runs carry the tenant in their ID, so their payloads are filed under it (#68)."""
        return scoped_id("exec", self._tenant, unique) if self._tenant else f"exec_{unique}"

    # --- the interface --------------------------------------------------------------

    async def start(
        self,
        input: dict[str, Any],
        idempotency_key: str | None = None,
        *,
        conversation: dict[str, Any] | None = None,
    ) -> ExecutionRecord:
        """Admit a run and return its record once it settles (waiting, finished, or stuck)."""
        return await self.settled(
            await self.admit(input, idempotency_key, conversation=conversation)
        )

    async def admit(
        self,
        input: dict[str, Any],
        idempotency_key: str | None = None,
        *,
        before_start: Callable[[str], Awaitable[None]] | None = None,
        conversation: dict[str, Any] | None = None,  # a chat agent's (ADR 0020 §2)
    ) -> str:
        """Check and start a run without waiting for it; returns its execution ID.

        `before_start(execution_id)` runs after every check and before the workflow
        starts, so a caller can record the run (the gateway's runs index) before the run
        can finish. A retry with the same idempotency key returns the same ID.
        """
        try:
            self._input_validator.validate(input)
        except JsonValidationError as exc:
            raise InputNotValid(f"input does not match contract.input: {exc.message}") from None
        if self.connections is not None:
            if self.context is None:
                raise ConnectionRequired("runs with connections need a trusted run context")
            await check_bindings(self.spec, self.context, self.connections)
        execution_id = self.execution_id_for(idempotency_key) if idempotency_key else self._new_id()
        if before_start is not None:
            await before_start(execution_id)
        # If the run already finished, its ID can't be reused: return the existing run.
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await self.client.start_workflow(
                AgentRunWorkflow.run,
                RunInput(
                    self._spec_doc,
                    input,
                    execution_id,
                    idempotency_key,
                    self.context.as_dict() if self.context else None,
                    self.package,
                    self.rate_card.as_dict() if self.rate_card is not None else None,
                    conversation,
                ),
                id=execution_id,
                search_attributes=TypedSearchAttributes(
                    [SearchAttributePair(TENANT_ID, self._tenant)] if self._tenant else []
                ),
                task_queue=self.task_queue,
                # A duplicate admission joins the existing run instead of starting another.
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        return execution_id

    async def get(self, execution_id: str, *, timeout: float = QUERY_SECONDS) -> ExecutionRecord:
        """The run's record, from the workflow itself: a query, which only a running
        worker answers. None answering within `timeout` is WorkerUnavailable (#230)."""
        from datetime import timedelta

        try:
            data = await self._handle(execution_id).query(
                AgentRunWorkflow.get_record, rpc_timeout=timedelta(seconds=max(timeout, 0.1))
            )
        except RPCError as exc:
            if "not found" in str(exc).lower():
                raise ExecutionNotFound(execution_id) from None
            if _no_worker(exc):
                raise WorkerUnavailable(
                    f"no worker answered for run {execution_id}; ask again shortly"
                ) from None
            raise
        record = _record(data)
        if record is None:
            raise SignalRejected(f"run {execution_id} has not started yet")
        if record.tenant_id != self._tenant:  # another tenant's run looks like a missing one
            raise ExecutionNotFound(execution_id)
        return record

    @property
    def _tenant(self) -> str | None:
        return None if self.context is None else self.context.tenant_id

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
        # Settled, not finished: a run cancelled mid-write needs reconciliation, and
        # waits for it; waiting for the workflow to end would hang the caller (#207).
        return await self.settled(execution_id)

    # --- helpers --------------------------------------------------------------------

    async def settled(self, execution_id: str, timeout: float | None = None) -> ExecutionRecord:
        """Poll until the run is no longer actively running."""
        timeout = self.settle_timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        delay = 0.05  # prompt for quick runs, then backing off to a query a second
        while True:
            try:
                remaining = max(deadline - time.monotonic(), 0.1)
                record = await self.get(execution_id, timeout=min(QUERY_SECONDS, remaining))
                if record.status is not RunStatus.RUNNING:
                    return record
            except (SignalRejected, WorkerUnavailable):
                pass  # not started yet, or no worker to answer yet: keep to the deadline
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {execution_id} did not settle within {timeout}s")
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 1.0)

    def _handle(self, execution_id: str) -> WorkflowHandle[Any, Any]:
        return self.client.get_workflow_handle(execution_id)

    async def _update(self, execution_id: str, update: Any, req: Any) -> None:
        await self.get(execution_id)  # only runs of this engine's tenant
        try:
            from datetime import timedelta

            # Bounded: a worker that has only just gone isn't "no poller seen" yet.
            await self._handle(execution_id).execute_update(
                update, req, rpc_timeout=timedelta(seconds=UPDATE_SECONDS)
            )
        except WorkflowUpdateFailedError as exc:
            message = getattr(exc.cause, "message", None) or str(exc.cause or exc)
            raise SignalRejected(message) from None
        except RPCError as exc:
            if _no_worker(exc):  # the run's state was read without one (#239); this needs one
                raise WorkerUnavailable(
                    f"no worker is running run {execution_id} to take this; try again shortly"
                ) from None
            # A finished workflow accepts no updates; report it like the in-memory engine.
            record = await self.get(execution_id)
            if record.status.terminal:
                raise SignalRejected(f"the run is {record.status.value}") from None
            raise exc


UPDATE_SECONDS = 30.0  # an approval or signal is quick for a worker that's there


def _no_worker(exc: RPCError) -> bool:
    """No worker is there to answer: it timed out, or Temporal says nobody polls the run's
    queue (a query or update fails fast then, rather than waiting)."""
    from temporalio.service import RPCStatusCode

    text = str(exc).lower()
    return (
        exc.status in (RPCStatusCode.DEADLINE_EXCEEDED, RPCStatusCode.CANCELLED)
        or "timeout" in text
        or "no poller seen" in text
    )
