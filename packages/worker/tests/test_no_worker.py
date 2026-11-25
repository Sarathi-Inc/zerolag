"""A run whose workers are all stopped (#230): asking about it says so, promptly and
retryably, instead of failing after a long RPC timeout; waiting for it ends in an
ordinary timeout, so the gateway answers "started" (202)."""

import time
import uuid

import pytest
import pytest_asyncio
from worker_support import spec_of

from agent_engine.errors import WorkerUnavailable
from agent_worker import TemporalEngine


@pytest_asyncio.fixture(scope="module")
async def env():
    """Its own real-time dev server: runs left with no worker would otherwise hold the
    shared time-skipping server's clock for every later test (its timers stall)."""
    from temporalio.common import SearchAttributeKey
    from temporalio.testing import WorkflowEnvironment

    async with await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    ) as environment:
        yield environment


@pytest.fixture
def engine(env):
    """An engine on a queue no worker polls."""
    return TemporalEngine(
        env.client, spec_of("support-triage"), task_queue=f"nobody-{uuid.uuid4().hex[:8]}"
    )


async def started(engine):
    from agent_worker.workflow import AgentRunWorkflow  # noqa: F401  (registered type)

    return await engine.admit({"message": "Where is my order?", "customer_email": "a@b.co"})


async def test_asking_about_a_run_with_no_worker_says_so_quickly(env, engine):
    execution_id = await started(engine)
    t0 = time.monotonic()
    with pytest.raises(WorkerUnavailable, match="ask again shortly"):
        await engine.get(execution_id, timeout=1.0)
    assert time.monotonic() - t0 < 10  # bounded, not the RPC's own long timeout
    await env.client.get_workflow_handle(execution_id).terminate("test over")


async def test_waiting_for_a_run_with_no_worker_ends_in_a_plain_timeout(env, engine):
    execution_id = await started(engine)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        await engine.settled(execution_id, timeout=2.0)
    assert time.monotonic() - t0 < 12  # the budget, plus at most one bounded question
    await env.client.get_workflow_handle(execution_id).terminate("test over")


def test_no_poller_and_timeouts_mean_no_worker():
    """#239: a run's state is read without a worker, so an approval or signal is the first
    call to find none. Temporal says so fast ("no poller seen") or times out."""
    from temporalio.service import RPCError, RPCStatusCode

    from agent_worker.client import _no_worker

    none = RPCError("no poller seen for task queue recently, worker may be down",
                    RPCStatusCode.FAILED_PRECONDITION, b"")  # fmt: skip
    assert _no_worker(none)
    assert _no_worker(RPCError("deadline", RPCStatusCode.DEADLINE_EXCEEDED, b""))
    assert not _no_worker(RPCError("workflow not found", RPCStatusCode.NOT_FOUND, b""))
    assert not _no_worker(RPCError("permission denied", RPCStatusCode.PERMISSION_DENIED, b""))
