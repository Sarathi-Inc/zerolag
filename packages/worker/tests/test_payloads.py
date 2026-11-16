"""Large payloads stay out of workflow history (#55, acceptance #19)."""

import json
import os

import pytest
import pytest_asyncio
from temporalio.api.common.v1 import Payload
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer
from worker_support import example, running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunStatus
from agent_worker import (
    AgentRunWorkflow,
    InMemoryObjectStore,
    OffloadingCodec,
    PayloadIntegrityError,
    S3ObjectStore,
    data_converter,
)
from agent_worker.payloads import REF_ENCODING, iter_payloads

THRESHOLD = 4096
BIG = "x" * 50_000  # one draft body: well over the threshold


def payload(n: int) -> Payload:
    return Payload(metadata={"encoding": b"json/plain"}, data=json.dumps("y" * n).encode())


# --- the codec ------------------------------------------------------------------------


async def test_small_payloads_stay_inline():
    store = InMemoryObjectStore()
    codec = OffloadingCodec(store, threshold=THRESHOLD)
    small = payload(100)
    assert await codec.encode([small]) == [small]
    assert store.objects == {}


async def test_large_payloads_are_offloaded_and_restored():
    store = InMemoryObjectStore()
    codec = OffloadingCodec(store, threshold=THRESHOLD)
    big = payload(20_000)
    [encoded] = await codec.encode([big])
    assert encoded.metadata["encoding"] == REF_ENCODING
    ref = json.loads(encoded.data)
    assert ref["ref"].startswith("payloads/sha256/")
    assert ref["digest"] == "sha256:" + ref["ref"].rsplit("/", 1)[1]
    assert encoded.ByteSize() < big.ByteSize() / 50  # a few hundred bytes instead of 20 KB
    assert await codec.decode([encoded]) == [big]


async def test_identical_payloads_are_stored_once():
    store = InMemoryObjectStore()
    codec = OffloadingCodec(store, threshold=THRESHOLD)
    await codec.encode([payload(20_000), payload(20_000)])
    assert len(store.objects) == 1


async def test_tampered_payload_is_rejected():
    store = InMemoryObjectStore()
    codec = OffloadingCodec(store, threshold=THRESHOLD)
    [encoded] = await codec.encode([payload(20_000)])
    key = json.loads(encoded.data)["ref"]
    store.objects[key] = payload(20_001).SerializeToString()
    with pytest.raises(PayloadIntegrityError, match="does not match its digest"):
        await codec.decode([encoded])


async def test_missing_payload_is_rejected():
    codec = OffloadingCodec(InMemoryObjectStore(), threshold=THRESHOLD)
    [encoded] = await OffloadingCodec(InMemoryObjectStore(), threshold=THRESHOLD).encode(
        [payload(20_000)]
    )
    with pytest.raises(PayloadIntegrityError, match="missing"):
        await codec.decode([encoded])


def test_threshold_must_be_positive():
    with pytest.raises(ValueError):
        OffloadingCodec(InMemoryObjectStore(), threshold=0)


# --- on Temporal --------------------------------------------------------------------------

STORE = InMemoryObjectStore()


@pytest_asyncio.fixture(scope="module")
async def env():
    """A test server whose clients and workers share the offloading converter."""
    converter = data_converter(STORE, threshold=THRESHOLD)
    async with await WorkflowEnvironment.start_time_skipping(data_converter=converter) as e:
        yield e


def big_drafts():
    data = example("invoice-reminders")
    return spec_of(data), {
        "models": FakeModels(
            {"draft": lambda c: {"subject": c.input["invoice"]["invoice_id"], "body": BIG}}
        ),
        "connectors": FakeConnectors(
            {
                "list_overdue": {
                    "invoices": [
                        {"invoice_id": "inv_1", "amount_due": 1.0, "currency": "USD"},
                        {"invoice_id": "inv_2", "amount_due": 2.0, "currency": "USD"},
                    ]
                },
                "send": {"sent": True},
            }
        ),
    }


async def test_large_outputs_never_enter_history(env):
    spec, ex = big_drafts()
    async with running(env, spec, **ex) as engine:
        run = await engine.start({"customer_id": "c_1"})
        pending = run.pending[0]
        assert len(pending["payload"]["messages"][0]["body"]) == 50_000  # decoded for callers
        run = await engine.approve(
            run.execution_id,
            "approve",
            token=pending["token"],
            decision="approved",
            approver="u_1",
            role="finance_manager",
            payload_hash=pending["payload_hash"],
        )
        history = await env.client.get_workflow_handle(run.execution_id).fetch_history()

    assert run.status is RunStatus.SUCCEEDED
    [send] = ex["connectors"].calls_for("send")
    assert send.input["messages"][1]["body"] == BIG  # the activity got the real data

    found = [p for event in history.events for p in iter_payloads(event)]
    assert found, "expected payloads in history"
    assert max(p.ByteSize() for p in found) <= THRESHOLD  # nothing large is stored inline
    offloaded = [p for p in found if p.metadata.get("encoding") == REF_ENCODING]
    # each draft's output, the send activity's input, and the workflow result
    assert len(offloaded) >= 4
    for p in offloaded:
        ref = json.loads(p.data)
        assert ref["ref"] in STORE.objects
        assert ref["size"] > THRESHOLD


async def test_offloaded_history_replays(env):
    spec, ex = big_drafts()
    async with running(env, spec, **ex) as engine:
        run = await engine.start({"customer_id": "c_2"})
        history = await env.client.get_workflow_handle(run.execution_id).fetch_history()
    converter = data_converter(STORE, threshold=THRESHOLD)
    await Replayer(workflows=[AgentRunWorkflow], data_converter=converter).replay_workflow(history)
    # Without the objects, replay can't rebuild the run, and says so.
    empty = data_converter(InMemoryObjectStore(), threshold=THRESHOLD)
    replay = await Replayer(workflows=[AgentRunWorkflow], data_converter=empty).replay_workflow(
        history, raise_on_replay_failure=False
    )
    assert replay.replay_failure is not None


# --- against a real S3 API (the local stack) ---------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("AGENT_BUILDER_S3_ENDPOINT"),
    reason="set AGENT_BUILDER_S3_ENDPOINT (e.g. http://127.0.0.1:8333) to test against SeaweedFS",
)
async def test_s3_store_round_trip():
    store = S3ObjectStore(
        os.environ.get("AGENT_BUILDER_S3_BUCKET", "agent-payloads"),
        endpoint_url=os.environ["AGENT_BUILDER_S3_ENDPOINT"],
        access_key=os.environ.get("AGENT_BUILDER_S3_ACCESS_KEY", "local-access-key"),
        secret_key=os.environ.get("AGENT_BUILDER_S3_SECRET_KEY", "local-secret-key-only"),
    )
    codec = OffloadingCodec(store, threshold=THRESHOLD, prefix="test-payloads")
    big = payload(30_000)
    [encoded] = await codec.encode([big])
    assert encoded.metadata["encoding"] == REF_ENCODING
    assert await codec.decode([encoded]) == [big]
    missing = Payload(
        metadata={"encoding": REF_ENCODING}, data=encoded.data.replace(b"sha256/", b"sha256/0")
    )
    with pytest.raises(PayloadIntegrityError):
        await codec.decode([missing])


@pytest.mark.skipif(
    not os.environ.get("AGENT_BUILDER_S3_ENDPOINT"),
    reason="set AGENT_BUILDER_S3_ENDPOINT (e.g. http://127.0.0.1:8333) to test against SeaweedFS",
)
def test_s3_store_lists_and_deletes_by_prefix():
    """Tenant deletion (#82) removes everything under a tenant's prefix, and nothing else."""
    import uuid

    store = S3ObjectStore(
        os.environ.get("AGENT_BUILDER_S3_BUCKET", "agent-payloads"),
        endpoint_url=os.environ["AGENT_BUILDER_S3_ENDPOINT"],
        access_key=os.environ.get("AGENT_BUILDER_S3_ACCESS_KEY", "local-access-key"),
        secret_key=os.environ.get("AGENT_BUILDER_S3_SECRET_KEY", "local-secret-key-only"),
    )
    run = uuid.uuid4().hex[:8]
    mine, theirs = f"test-{run}/tenants/a/", f"test-{run}/tenants/b/"
    for i in range(3):
        store.put(f"{mine}knowledge/{i}", b"x")
    store.put(f"{theirs}knowledge/0", b"y")
    assert len(store.list_prefix(mine)) == 3
    assert store.delete_prefix(mine) == 3
    assert store.list_prefix(mine) == []
    assert store.list_prefix(theirs) == [f"{theirs}knowledge/0"]
    store.delete_prefix(theirs)
