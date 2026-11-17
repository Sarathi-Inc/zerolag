"""Offloaded payloads under each tenant's prefix (#68, acceptance #21).

The tenant comes from the workflow ID, which Temporal passes to the codec as
its serialization context: never from payload content.
"""

import json
import time
import uuid

import pytest
import pytest_asyncio
from temporalio.api.common.v1 import Payload
from temporalio.converter import ActivitySerializationContext, WorkflowSerializationContext
from temporalio.testing import WorkflowEnvironment
from worker_support import example, spec_of, terminate_open

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus
from agent_worker import TemporalEngine, build_worker
from agent_worker.client import register_search_attributes
from agent_worker.encryption import CompositeCodec, EncryptionCodec, InMemoryKeyService
from agent_worker.ids import scoped_id, tenant_of
from agent_worker.payloads import (
    REF_ENCODING,
    InMemoryObjectStore,
    OffloadingCodec,
    PayloadIntegrityError,
    data_converter,
    payload_prefix,
)

ACME, GLOBEX = str(uuid.uuid4()), str(uuid.uuid4())
THRESHOLD = 1024


def big(n=5000, fill=b"x"):
    return Payload(metadata={"encoding": b"binary/plain"}, data=fill * n)


def in_run(codec, tenant, kind="workflow"):
    wid = scoped_id("exec", tenant, uuid.uuid4().hex) if tenant else f"exec_{uuid.uuid4().hex}"
    if kind == "workflow":
        return codec.with_context(WorkflowSerializationContext(namespace="ns", workflow_id=wid))
    return codec.with_context(
        ActivitySerializationContext(
            namespace="ns",
            activity_id="1",
            activity_type="agent.model",
            activity_task_queue="q",
            workflow_id=wid,
            workflow_type="AgentRun",
            is_local=False,
        )
    )


def key_of(ref: Payload) -> str:
    assert ref.metadata["encoding"] == REF_ENCODING
    return json.loads(ref.data)["ref"]


# --- IDs --------------------------------------------------------------------------------------


def test_scoped_ids_carry_the_tenant():
    wid = scoped_id("exec", ACME, "abc123")
    assert wid == f"exec_t{uuid.UUID(ACME).hex}_abc123"
    assert tenant_of(wid) == ACME
    for unscoped in (
        None,
        "",
        "exec_abc",
        "delete-tenant-x",
        f"exec_t{'z' * 32}_x",
        "Exec_t" + "0" * 32 + "_x",
    ):
        assert tenant_of(unscoped) is None
    with pytest.raises(ValueError):
        scoped_id("exec", "not-a-tenant", "x")
    with pytest.raises(ValueError):
        scoped_id("Bad Kind", ACME, "x")


# --- the codec ------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["workflow", "activity"])
async def test_a_tenants_payloads_are_filed_under_its_prefix(kind):
    store = InMemoryObjectStore()
    codec = in_run(OffloadingCodec(store, threshold=THRESHOLD), ACME, kind)
    [ref] = await codec.encode([big()])
    assert key_of(ref).startswith(payload_prefix(ACME) + "sha256/")
    assert await codec.decode([ref]) == [big()]


async def test_runs_without_a_tenant_keep_the_shared_prefix():
    store = InMemoryObjectStore()
    codec = in_run(OffloadingCodec(store, threshold=THRESHOLD), None)
    [ref] = await codec.encode([big()])
    assert key_of(ref).startswith("payloads/sha256/")


async def test_another_tenants_payload_is_refused():
    store = InMemoryObjectStore()
    base = OffloadingCodec(store, threshold=THRESHOLD)
    [ref] = await in_run(base, ACME).encode([big()])
    with pytest.raises(PayloadIntegrityError, match="another tenant"):
        await in_run(base, GLOBEX).decode([ref])
    with pytest.raises(PayloadIntegrityError, match="another tenant"):
        await in_run(base, None).decode([ref])  # a run without a tenant
    with pytest.raises(PayloadIntegrityError, match="another tenant"):
        await base.decode([ref])  # no context at all


async def test_forged_references_outside_payload_storage_are_refused():
    store = InMemoryObjectStore()
    store.put(f"tenants/{ACME}/knowledge/src/v1/original", b"a private document")
    codec = in_run(OffloadingCodec(store, threshold=THRESHOLD), ACME)
    for key in (f"tenants/{ACME}/knowledge/src/v1/original", "secrets/x", "payloads/../x"):
        forged = Payload(
            metadata={"encoding": REF_ENCODING},
            data=json.dumps({"ref": key, "digest": "sha256:0", "size": 1}).encode(),
        )
        with pytest.raises(PayloadIntegrityError, match="outside payload storage"):
            await codec.decode([forged])
    malformed = Payload(metadata={"encoding": REF_ENCODING}, data=b"not json")
    with pytest.raises(PayloadIntegrityError, match="malformed"):
        await codec.decode([malformed])


async def test_payloads_from_before_tenant_prefixes_stay_readable():
    store = InMemoryObjectStore()
    [legacy] = await OffloadingCodec(store, threshold=THRESHOLD).encode([big()])  # no context
    assert key_of(legacy).startswith("payloads/sha256/")
    assert await in_run(OffloadingCodec(store, threshold=THRESHOLD), ACME).decode([legacy]) == [
        big()
    ]


async def test_identical_payloads_are_shared_within_a_tenant_only():
    store = InMemoryObjectStore()
    base = OffloadingCodec(store, threshold=THRESHOLD)
    a1 = key_of((await in_run(base, ACME).encode([big()]))[0])
    a2 = key_of((await in_run(base, ACME).encode([big()]))[0])
    b = key_of((await in_run(base, GLOBEX).encode([big()]))[0])
    assert a1 == a2 and a1 != b
    assert len(store.objects) == 2


async def test_the_codec_server_can_decode_any_tenant():
    store = InMemoryObjectStore()
    [ref] = await in_run(OffloadingCodec(store, threshold=THRESHOLD), ACME).encode([big()])
    server = OffloadingCodec(store, threshold=THRESHOLD, any_tenant=True)
    assert await server.decode([ref]) == [big()]


async def test_context_reaches_the_offloading_codec_through_encryption():
    store = InMemoryObjectStore()
    composite = CompositeCodec(
        [EncryptionCodec(InMemoryKeyService()), OffloadingCodec(store, threshold=THRESHOLD)]
    )
    scoped = in_run(composite, ACME)
    [ref] = await scoped.encode([big()])
    assert key_of(ref).startswith(payload_prefix(ACME))
    assert await scoped.decode([ref]) == [big()]
    with pytest.raises(PayloadIntegrityError):
        await in_run(composite, GLOBEX).decode([ref])


def test_old_payloads_expire_by_prefix():
    store = InMemoryObjectStore()
    store.put(f"{payload_prefix(ACME)}sha256/old", b"1")
    store.put(f"{payload_prefix(ACME)}sha256/new", b"2")
    store.put(f"{payload_prefix(GLOBEX)}sha256/old", b"3")
    store.written[f"{payload_prefix(ACME)}sha256/old"] = time.time() - 40 * 86400
    store.written[f"{payload_prefix(GLOBEX)}sha256/old"] = time.time() - 40 * 86400
    cutoff = time.time() - 35 * 86400
    assert store.delete_older_than(payload_prefix(ACME), cutoff) == 1
    assert set(store.objects) == {
        f"{payload_prefix(ACME)}sha256/new",
        f"{payload_prefix(GLOBEX)}sha256/old",  # another tenant's: a separate pass
    }


# --- end to end on Temporal ------------------------------------------------------------------

STORE = InMemoryObjectStore()


@pytest_asyncio.fixture(scope="module")
async def env():
    converter = data_converter(STORE, threshold=THRESHOLD, keys=InMemoryKeyService())
    async with await WorkflowEnvironment.start_time_skipping(data_converter=converter) as e:
        await register_search_attributes(e.client)
        yield e


async def test_a_tenant_runs_payloads_land_under_its_prefix_end_to_end(env):
    """The SDK gives the codec the run's workflow ID on every path: client, workflow, activity."""
    data = example("invoice-reminders")
    spec = spec_of(data)
    body = "y" * 20_000
    models = FakeModels({"draft": lambda c: {"subject": "s", "body": body}})
    invoices = {"invoices": [{"invoice_id": "inv_1", "amount_due": 1.0, "currency": "USD"}]}
    connectors = FakeConnectors({"list_overdue": invoices, "send": {"id": "m_1"}})
    queue = f"q-{uuid.uuid4().hex[:8]}"
    before = set(STORE.objects)
    engine = TemporalEngine(env.client, spec, task_queue=queue, context=RunContext(ACME, "alice"))
    run = None
    try:
        async with build_worker(
            env.client,
            models=models,
            connectors=connectors,
            task_queue=queue,
            max_cached_workflows=0,
        ):
            run = await engine.start({"customer_id": "c_1"})
            assert tenant_of(run.execution_id) == ACME
            pending = run.pending[0]
            assert pending["payload"]["messages"][0]["body"] == body  # decoded for the caller
            run = await engine.approve(
                run.execution_id,
                "approve",
                token=pending["token"],
                decision="approved",
                approver="u",
                role="finance_manager",
                payload_hash=pending["payload_hash"],
            )
    finally:
        if run is not None:
            await terminate_open(env, [run.execution_id])
    assert run.status is RunStatus.SUCCEEDED
    new = set(STORE.objects) - before
    assert new and all(k.startswith(payload_prefix(ACME)) for k in new)
    # Tenant deletion empties the prefix, and the run's payloads go with it.
    assert STORE.delete_prefix(f"tenants/{ACME}/") == len(new)
    assert STORE.list_prefix(f"tenants/{ACME}/") == []
