"""Connection steps for the API, run on the worker (ADR 0009 §5, amended for #216).

The gateway can't read or write connection secrets, but starting and finishing an
OAuth sign-in, and revoking a connection, both need them. So the gateway starts one
short `ConnectionOp` workflow per step, on the `connections` task queue, and waits for
its result: the connection's record, and the URL to visit when a sign-in starts.

What enters the workflow's history: tenant, principal, connector, display name, and for
finishing a sign-in the provider's `state` and authorisation `code`. The code is
single-use and useless without the PKCE verifier, which stays in OpenBao; history is
also encrypted by the payload codec. Tokens and API keys never enter it: the activity
writes them to OpenBao itself and returns only the record.

Each workflow is scoped to its tenant (its ID and `AgentTenantId`), so tenant deletion
finds and deletes its history with the tenant's runs.

A step runs once (no retries): an authorisation code can't be exchanged twice, and a
person who sees a failure can start again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from temporalio.client import Client, WorkflowFailureError
    from temporalio.common import SearchAttributePair, TypedSearchAttributes
    from temporalio.worker import Worker

from .ids import scoped_id

TASK_QUEUE = "connections"
_ONCE = RetryPolicy(maximum_attempts=1)


@dataclass
class ConnectionOp:
    op: str  # one of agent_connections.ops.OPS
    args: dict[str, Any] = field(default_factory=dict)


@workflow.defn(name="ConnectionOp")
class ConnectionOpWorkflow:
    @workflow.run
    async def run(self, inp: ConnectionOp) -> dict[str, Any]:
        return await workflow.execute_activity(
            "connections.step",
            inp,
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_ONCE,
        )


class ConnectionActivities:
    def __init__(self, connections: Any) -> None:  # agent_connections.ConnectionService
        self.connections = connections

    @activity.defn(name="connections.step")
    async def step(self, inp: ConnectionOp) -> dict[str, Any]:
        from agent_connections import ConnectionOpFailed, run_op

        try:
            return await run_op(self.connections, inp.op, inp.args)
        except ConnectionOpFailed as exc:
            # Not retryable, and the code travels with it to the gateway.
            raise ApplicationError(str(exc), type=exc.code, non_retryable=True) from None

    def all(self) -> list[Any]:
        return [self.step]


def build_connections_worker(
    client: Client, activities: ConnectionActivities, *, task_queue: str = TASK_QUEUE
) -> Worker:
    from .worker import workflow_runner

    return Worker(
        client,
        task_queue=task_queue,
        workflows=[ConnectionOpWorkflow],
        activities=activities.all(),
        workflow_runner=workflow_runner(),
    )


class TemporalConnectionOps:
    """What the gateway uses: each step as a `ConnectionOp` workflow, waited for."""

    def __init__(self, client: Client, *, task_queue: str = TASK_QUEUE, timeout: float = 90.0):
        self.client, self.task_queue, self.timeout = client, task_queue, timeout

    async def __call__(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        from agent_connections import ConnectionOpFailed

        from .client import TENANT_ID

        tenant = args["tenant_id"]
        try:
            return await self.client.execute_workflow(
                ConnectionOpWorkflow.run,
                ConnectionOp(op, args),
                id=scoped_id("connection", tenant, uuid.uuid4().hex),
                search_attributes=TypedSearchAttributes([SearchAttributePair(TENANT_ID, tenant)]),
                task_queue=self.task_queue,
                execution_timeout=timedelta(seconds=self.timeout),
                result_type=dict,
            )
        except WorkflowFailureError as exc:
            cause = exc.cause
            while cause is not None and not isinstance(cause, ApplicationError):
                cause = getattr(cause, "cause", None)
            if isinstance(cause, ApplicationError) and cause.type:
                raise ConnectionOpFailed(cause.type, cause.message) from None
            raise
