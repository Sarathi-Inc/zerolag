"""Runs whose data can't be decrypted end as failed (#279), and only those: a run the
key service still opens is left alone, and so is everything while it can't be reached."""

import uuid

import pytest
import pytest_asyncio
from temporalio.client import Client
from temporalio.common import SearchAttributeKey, SearchAttributePair, TypedSearchAttributes
from temporalio.testing import WorkflowEnvironment

from agent_worker.encryption import InMemoryKeyService, KeyServiceUnavailable
from agent_worker.payloads import data_converter
from agent_worker.undecryptable import REASON, end_undecryptable

TENANT = SearchAttributeKey.for_keyword("AgentTenantId")
ACME = "0d5c4f6e-1b2a-4c3d-8e9f-0a1b2c3d4e5f"


@pytest_asyncio.fixture
async def server():
    async with await WorkflowEnvironment.start_local(search_attributes=[TENANT]) as env:
        yield env


async def client_of(env, keys, store=None):
    """A fresh client: its codec holds no data key, as a restarted worker wouldn't. With
    a store, every payload is offloaded to it, per tenant, as large ones are."""
    converter = data_converter(store, keys=keys, threshold=1) if store else data_converter(
        keys=keys)  # fmt: skip
    return await Client.connect(env.client.service_client.config.target_host,
                                namespace=env.client.namespace,
                                data_converter=converter)  # fmt: skip


async def a_run(env, keys, tenant, store=None):
    """An AgentRun nobody works on: its first workflow task stays pending. Its ID carries
    its tenant, as a real run's does, so offloaded payloads are filed under the tenant."""
    from agent_worker.ids import scoped_id

    run_id = scoped_id("exec", tenant, uuid.uuid4().hex)
    client = await client_of(env, keys, store)
    await client.start_workflow(
        "AgentRun", {"spec": "x", "input": {"secret": "data"}}, id=run_id,
        task_queue="nobody-polls-this",
        search_attributes=TypedSearchAttributes([SearchAttributePair(TENANT, tenant)]),
    )  # fmt: skip
    return run_id


class RunIndex:
    def __init__(self):
        self.calls = []

    async def finished(self, tenant_id, execution_id, status, reason):
        self.calls.append((tenant_id, execution_id, status, reason))


async def listed(env, n):
    """Temporal's list is updated a moment after a start: wait until the sweep would see
    all n runs, or a test that expects nothing ended would pass on an empty list."""
    import asyncio

    from agent_worker.undecryptable import QUERY

    for _ in range(100):
        if (await env.client.count_workflows(QUERY)).count >= n:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"{n} runs never showed in the list")


async def status(env, run_id):
    return (await env.client.get_workflow_handle(run_id).describe()).status.name


async def test_a_run_no_key_opens_ends_as_failed_and_one_that_opens_doesnt(server):
    keys = InMemoryKeyService()
    lost = await a_run(server, keys, ACME)  # sealed under key version 1
    keys.rotate()
    kept = await a_run(server, keys, ACME)  # under version 2
    keys.retire(1)  # version 1 is gone: `lost` can't be read any more
    await listed(server, 2)

    index = RunIndex()
    sweeper = await client_of(server, keys)
    assert await end_undecryptable(sweeper, index, min_attempts=1) == 1
    assert index.calls == [(ACME, lost, "failed", REASON)]
    assert await status(server, lost) == "TERMINATED"
    assert await status(server, kept) == "RUNNING"
    assert await end_undecryptable(sweeper, index, min_attempts=1) == 0  # once


async def test_an_offloaded_input_is_read_as_its_run_reads_it(server):
    """With an object store, payloads are offloaded per tenant: the input is fetched in
    its run's context, then found undecryptable."""
    from agent_worker.payloads import InMemoryObjectStore

    keys, store = InMemoryKeyService(), InMemoryObjectStore()
    lost = await a_run(server, keys, ACME, store)
    keys.rotate()
    kept = await a_run(server, keys, ACME, store)
    keys.retire(1)
    await listed(server, 2)
    index = RunIndex()
    sweeper = await client_of(server, keys, store)
    assert await end_undecryptable(sweeper, index, min_attempts=1) == 1
    assert [c[1] for c in index.calls] == [lost] and await status(server, kept) == "RUNNING"


async def test_a_run_whose_task_hasnt_failed_enough_is_left_alone(server):
    keys = InMemoryKeyService()
    lost = await a_run(server, keys, ACME)
    keys.rotate()
    keys.retire(1)
    await listed(server, 1)
    index = RunIndex()
    # Its first task is pending at attempt 1: not (yet) stuck.
    assert await end_undecryptable(await client_of(server, keys), index) == 0
    assert index.calls == [] and await status(server, lost) == "RUNNING"


async def test_nothing_ends_while_the_key_service_cant_be_reached(server):
    keys = InMemoryKeyService()
    lost = await a_run(server, keys, ACME)
    await listed(server, 1)

    class Down(InMemoryKeyService):
        def unwrap(self, _wrapped):
            raise KeyServiceUnavailable("OpenBao unreachable")

    index = RunIndex()
    assert await end_undecryptable(await client_of(server, Down()), index, min_attempts=1) == 0
    assert index.calls == [] and await status(server, lost) == "RUNNING"


async def test_a_run_without_its_tenant_is_left_alone(server):
    keys = InMemoryKeyService()
    client = await client_of(server, keys)
    await client.start_workflow("AgentRun", {"x": 1}, id="exec_untagged",
                                task_queue="nobody-polls-this")  # fmt: skip
    keys.rotate()
    keys.retire(1)
    await listed(server, 1)
    index = RunIndex()
    assert await end_undecryptable(await client_of(server, keys), index, min_attempts=1) == 0
    assert await status(server, "exec_untagged") == "RUNNING"


@pytest.mark.parametrize("attempt, ends", [(2, False), (3, True)])
async def test_stuck_means_at_least_three_failed_attempts(attempt, ends, monkeypatch):
    """By default (MIN_ATTEMPTS), from the task's attempt count alone."""
    from types import SimpleNamespace

    from agent_worker import undecryptable as u

    class Raw:
        def HasField(self, name):
            return name == "pending_workflow_task"

        pending_workflow_task = SimpleNamespace(attempt=attempt)

    class Handle:
        terminated = False

        async def describe(self):
            return SimpleNamespace(raw_description=Raw())

        async def terminate(self, reason):
            Handle.terminated = True

    class Fake:
        async def list_workflows(self, query, limit):
            yield SimpleNamespace(id="exec_1", run_id="r",
                                  typed_search_attributes=TypedSearchAttributes(
                                      [SearchAttributePair(TENANT, "t")]))  # fmt: skip

        def get_workflow_handle(self, *a, **k):
            return Handle()

    async def no_key(*a):
        return True

    monkeypatch.setattr(u, "undecryptable", no_key)
    index = RunIndex()
    assert await end_undecryptable(Fake(), index) == (1 if ends else 0)
    assert Handle.terminated is ends
