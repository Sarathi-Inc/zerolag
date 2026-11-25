"""A run's saved read model (#239): only what reads need, and stored as the run's own
payloads are, encrypted, offloaded under its tenant, and refused for another tenant."""

import uuid

import pytest

from agent_engine.state import ExecutionRecord, RunStatus
from agent_worker.encryption import InMemoryKeyService
from agent_worker.ids import scoped_id
from agent_worker.payloads import InMemoryObjectStore, PayloadIntegrityError, data_converter
from agent_worker.run_state import decode_state, encode_state, read_model

ACME, GLOBEX = str(uuid.uuid4()), str(uuid.uuid4())


def record(execution_id, **kw):
    made = ExecutionRecord(
        execution_id=execution_id,
        agent_id="invoice-reminders",
        agent_version="1.0.0",
        idempotency_key=None,
        input={"customer_id": "c_secret_input"},
        started_at=1_800_000_000.0,
        deadline_at=1_800_000_600.0,
        context={"tenant_id": ACME, "principal_id": "alice"},
        **kw,
    )
    made.journal = {
        "draft": {"status": "succeeded", "output": {"body": "journal-internal"}, "tokens": 12},
        "approve": {"status": "waiting", "kind": "approval", "token": "tok_secret",
                    "approver_roles": ["finance_manager"], "payload_hash": "sha256:" + "a" * 64},
    }  # fmt: skip
    return made


def test_the_model_holds_what_a_read_needs_and_no_more():
    model = read_model(record("exec_1", status=RunStatus.WAITING))
    assert set(model) == {
        *("execution_id", "agent_id", "agent_version", "principal_id", "status"),
        *("output", "error", "started_at", "deadline_at", "pending", "usage"),
    }
    assert model["status"] == "waiting" and model["usage"]["tokens"] == 12
    [pending] = model["pending"]
    assert pending["instance"] == "approve" and pending["token"] == "tok_secret"  # the gateway's
    text = repr(model)
    assert "c_secret_input" not in text and "journal-internal" not in text


async def test_it_is_encrypted_and_kept_under_its_tenant():
    store, keys = InMemoryObjectStore(), InMemoryKeyService()
    converter = data_converter(store, keys=keys, threshold=200)  # small: offload this one
    run = scoped_id("exec", ACME, uuid.uuid4().hex)
    model = read_model(record(run, status=RunStatus.WAITING))
    model["output"] = {"note": "x" * 500}
    data = await encode_state(converter, "default", run, model)
    assert b"tok_secret" not in data and b"invoice-reminders" not in data
    assert all(k.startswith(f"tenants/{ACME}/") for k in store.objects)  # offloaded, its own
    assert all(b"tok_secret" not in v for v in store.objects.values())  # encrypted there too
    back = await decode_state(converter, "default", run, data)
    assert back.status is RunStatus.WAITING and back.pending[0]["token"] == "tok_secret"
    assert back.usage()["tokens"] == 12 and back.output == {"note": "x" * 500}
    other = scoped_id("exec", GLOBEX, uuid.uuid4().hex)
    with pytest.raises(PayloadIntegrityError):  # another tenant's run can't read it
        await decode_state(converter, "default", other, data)
