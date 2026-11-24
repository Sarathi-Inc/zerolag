"""Encrypted workflow payloads (#57, ADR 0005 rule 5)."""

import json
import logging
import os
import urllib.error
import urllib.request
import uuid

import pytest
import pytest_asyncio
from google.protobuf import json_format
from temporalio.api.common.v1 import Payload, Payloads
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer
from worker_support import running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunStatus
from agent_worker import (
    AgentRunWorkflow,
    EncryptionCodec,
    InMemoryKeyService,
    InMemoryObjectStore,
    OpenBaoTransit,
    PayloadDecryptionError,
    data_converter,
)
from agent_worker.codec_server import CodecServer
from agent_worker.encryption import ENCRYPTED, CompositeCodec
from agent_worker.payloads import REF_ENCODING, OffloadingCodec, iter_payloads

SECRET = "ana.secret@example.com"


def payload(text: str) -> Payload:
    return Payload(metadata={"encoding": b"json/plain"}, data=json.dumps(text).encode())


# --- the codec -------------------------------------------------------------------------


async def test_round_trip_and_no_plain_text():
    codec = EncryptionCodec(InMemoryKeyService())
    original = payload(SECRET)
    [encrypted] = await codec.encode([original])
    assert encrypted.metadata["encoding"] == ENCRYPTED
    assert SECRET.encode() not in encrypted.SerializeToString()
    assert await codec.decode([encrypted]) == [original]


async def test_tampering_is_detected():
    codec = EncryptionCodec(InMemoryKeyService())
    [encrypted] = await codec.encode([payload(SECRET)])
    tampered = bytearray(encrypted.data)
    tampered[-1] ^= 1
    encrypted.data = bytes(tampered)
    with pytest.raises(PayloadDecryptionError, match="authentication"):
        await codec.decode([encrypted])


async def test_another_key_service_cannot_decrypt():
    [encrypted] = await EncryptionCodec(InMemoryKeyService()).encode([payload(SECRET)])
    with pytest.raises(PayloadDecryptionError):
        await EncryptionCodec(InMemoryKeyService()).decode([encrypted])


async def test_old_payloads_stay_readable_after_rotation():
    keys = InMemoryKeyService()
    [old] = await EncryptionCodec(keys).encode([payload("before")])
    keys.rotate()
    [new] = await EncryptionCodec(keys).encode([payload("after")])
    assert old.metadata["encryption-key"].startswith(b"test:v1:")
    assert new.metadata["encryption-key"].startswith(b"test:v2:")
    reader = EncryptionCodec(keys)
    assert await reader.decode([old, new]) == [payload("before"), payload("after")]


async def test_data_keys_are_reused_then_replaced():
    keys = InMemoryKeyService()
    codec = EncryptionCodec(keys, max_uses=50)
    await codec.encode([payload(str(i)) for i in range(120)])
    assert keys.generated == 3  # one key service call per 50 payloads, not per payload


async def test_unwrapped_keys_are_cached():
    keys = InMemoryKeyService()
    encrypted = await EncryptionCodec(keys).encode([payload("a"), payload("b")])
    reader = EncryptionCodec(keys)
    await reader.decode(encrypted)
    await reader.decode(encrypted)
    assert keys.unwrapped == 1


async def test_unencrypted_payloads_are_refused():
    """Review #2: swapping ciphertext for plain text must not get past decryption."""
    plain = payload("attacker-chosen data")
    with pytest.raises(PayloadDecryptionError, match="not encrypted"):
        await EncryptionCodec(InMemoryKeyService()).decode([plain])


async def test_plaintext_only_during_a_migration_window():
    plain = payload("from before encryption was turned on")
    codec = EncryptionCodec(InMemoryKeyService(), allow_plaintext=True)
    assert await codec.decode([plain]) == [plain]


async def test_plaintext_behind_a_reference_is_refused():
    """A ref to a plain object in the store is refused once fetched."""
    store = InMemoryObjectStore()
    [ref] = await OffloadingCodec(store, threshold=10).encode([payload("x" * 100)])
    codec = CompositeCodec([EncryptionCodec(InMemoryKeyService()), OffloadingCodec(store)])
    with pytest.raises(PayloadDecryptionError, match="not encrypted"):
        await codec.decode([ref])


@pytest.mark.parametrize(
    "damage",
    ["no_key", "truncated", "bad_key_text", "empty_data"],
)
async def test_malformed_encrypted_payloads_raise_the_documented_error(damage):
    """Review #7."""
    codec = EncryptionCodec(InMemoryKeyService())
    [p] = await codec.encode([payload("x")])
    if damage == "no_key":
        del p.metadata["encryption-key"]
    elif damage == "truncated":
        p.data = p.data[:10]
    elif damage == "bad_key_text":
        p.metadata["encryption-key"] = b"\xff\xfe"
    else:
        p.data = b""
    with pytest.raises(PayloadDecryptionError):
        await codec.decode([p])


async def test_retiring_a_key_version_takes_effect_after_the_cache_ttl():
    """Review #4: cached data keys expire, so retirement isn't delayed until restart."""
    import asyncio

    keys = InMemoryKeyService()
    [old] = await EncryptionCodec(keys).encode([payload("v1 data")])
    reader = EncryptionCodec(keys, key_cache_ttl_seconds=0.05)
    assert await reader.decode([old]) == [payload("v1 data")]  # now cached
    keys.rotate()
    keys.retire(1)
    assert await reader.decode([old]) == [payload("v1 data")]  # still within the TTL
    await asyncio.sleep(0.06)
    with pytest.raises(PayloadDecryptionError, match="retired"):
        await reader.decode([old])


async def test_encrypted_before_offloaded():
    store = InMemoryObjectStore()
    codec = CompositeCodec(
        [EncryptionCodec(InMemoryKeyService()), OffloadingCodec(store, threshold=1024)]
    )
    big = payload(SECRET * 500)
    [stored] = await codec.encode([big])
    assert stored.metadata["encoding"] == REF_ENCODING
    [blob] = store.objects.values()
    assert SECRET.encode() not in blob  # the object store holds ciphertext too
    assert await codec.decode([stored]) == [big]


# --- on Temporal --------------------------------------------------------------------------

KEYS = InMemoryKeyService()
STORE = InMemoryObjectStore()


@pytest_asyncio.fixture(scope="module")
async def env():
    converter = data_converter(STORE, threshold=4096, keys=KEYS)
    async with await WorkflowEnvironment.start_time_skipping(data_converter=converter) as e:
        yield e


async def test_history_holds_no_plain_text(env):
    ex = {
        "models": FakeModels({"classify": {"category": "billing", "urgent": True}}),
        "connectors": FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
    }
    run_input = {"message": f"Please email me at {SECRET}", "customer_email": SECRET}
    async with running(env, spec_of("support-triage"), **ex) as engine:
        run = await engine.start(run_input)
        history = await env.client.get_workflow_handle(run.execution_id).fetch_history()
    assert run.status is RunStatus.SUCCEEDED
    assert ex["connectors"].calls[0].input["requester"] == SECRET  # the activity got real data
    found = [p for e in history.events for p in iter_payloads(e)]
    assert found
    assert all(p.metadata.get("encoding") in (ENCRYPTED, REF_ENCODING) for p in found)
    raw = b"".join(e.SerializeToString() for e in history.events)
    assert SECRET.encode() not in raw
    assert b"charged" not in raw and b"billing" not in raw

    await Replayer(
        workflows=[AgentRunWorkflow],
        data_converter=data_converter(STORE, threshold=4096, keys=KEYS),
    ).replay_workflow(history)
    stranger = data_converter(STORE, threshold=4096, keys=InMemoryKeyService())
    result = await Replayer(workflows=[AgentRunWorkflow], data_converter=stranger).replay_workflow(
        history, raise_on_replay_failure=False
    )
    assert result.replay_failure is not None  # without the key, nothing can be read


# --- the codec server -----------------------------------------------------------------------


@pytest.fixture
def server():
    keys = InMemoryKeyService()
    s = CodecServer(EncryptionCodec(keys), token="s3cret-token", port=0)
    s.start()
    yield s, keys
    s.stop()


def post(server, path, body, token=None, method="POST"):
    request = urllib.request.Request(
        f"{server.address}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-Namespace": "dev"}
        | ({"Authorization": f"Bearer {token}"} if token else {}),
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read() or b"{}")


async def test_codec_server_decodes_for_authorised_callers(server, caplog):
    s, keys = server
    originals = [payload(SECRET), payload("second")]
    encrypted = await EncryptionCodec(keys).encode(originals)
    body = json_format.MessageToDict(Payloads(payloads=encrypted))
    with caplog.at_level(logging.INFO, logger="agent_worker.codec.audit"):
        status, headers, reply = post(s, "/decode", body, token="s3cret-token")
    assert status == 200
    assert headers["Access-Control-Allow-Origin"] == "http://127.0.0.1:8080"
    decoded = json_format.ParseDict(reply, Payloads()).payloads
    assert list(decoded) == originals
    [line] = [json.loads(r.message) for r in caplog.records]
    assert line["outcome"] == "ok" and line["payloads"] == 2 and line["namespace"] == "dev"


@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_codec_server_rejects_unauthenticated_callers(server, token, caplog):
    s, _ = server
    with caplog.at_level(logging.INFO, logger="agent_worker.codec.audit"):
        status, _, reply = post(s, "/decode", {"payloads": []}, token=token)
    assert status == 401
    assert reply == {"error": "unauthorised"}
    assert json.loads(caplog.records[-1].message)["outcome"] == "denied"


def test_codec_server_encode_is_off_by_default(server):
    s, _ = server
    status, _, _ = post(s, "/encode", {"payloads": []}, token="s3cret-token")
    assert status == 404


def test_codec_server_cors_preflight(server):
    s, _ = server
    status, headers, _ = post(s, "/decode", None, method="OPTIONS")
    assert status == 204
    assert "Authorization" in headers["Access-Control-Allow-Headers"]


def raw_request(server, headers: dict, body: bytes = b"") -> tuple[int, str]:
    import http.client
    from urllib.parse import urlparse

    url = urlparse(server.address)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
    conn.putrequest("POST", "/decode")
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.endheaders()
    if body:
        conn.send(body)
    response = conn.getresponse()
    return response.status, response.read().decode()


@pytest.mark.parametrize("length", ["-1", "abc"])
def test_codec_server_rejects_bad_content_length(server, length, caplog):
    """Review #1: a negative or junk Content-Length is refused and audited."""
    s, _ = server
    with caplog.at_level(logging.INFO, logger="agent_worker.codec.audit"):
        status, body = raw_request(
            s, {"Authorization": "Bearer s3cret-token", "Content-Length": length}
        )
    assert status == 400
    assert "Content-Length" in body
    assert json.loads(caplog.records[-1].message)["outcome"] == "bad_length"


def test_codec_server_allows_both_local_ui_origins(server):
    """Review #5: the UI may be opened at localhost or 127.0.0.1."""
    s, _ = server
    for origin in ("http://localhost:8080", "http://127.0.0.1:8080"):
        request = urllib.request.Request(
            f"{s.address}/decode", headers={"Origin": origin}, method="OPTIONS"
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.headers["Access-Control-Allow-Origin"] == origin
    request = urllib.request.Request(
        f"{s.address}/decode", headers={"Origin": "http://evil.example"}, method="OPTIONS"
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.headers["Access-Control-Allow-Origin"] != "http://evil.example"


class DownKeys:
    def generate_data_key(self):
        raise AssertionError("not used")

    def unwrap(self, wrapped):
        from agent_worker.encryption import KeyServiceUnavailable

        raise KeyServiceUnavailable("OpenBao unreachable")


class SlowKeys(InMemoryKeyService):
    def unwrap(self, wrapped):
        import time

        time.sleep(2)
        return super().unwrap(wrapped)


async def test_codec_server_reports_outages_and_timeouts(caplog):
    """Review #8: an outage is a 503, a slow decode a 504, bad data a 400."""
    keys = InMemoryKeyService()
    encrypted = await EncryptionCodec(keys).encode([payload("x")])
    body = json_format.MessageToDict(Payloads(payloads=encrypted))

    down = CodecServer(EncryptionCodec(DownKeys()), token="t", port=0)
    slow_keys = SlowKeys()
    slow_keys.versions = keys.versions
    slow = CodecServer(EncryptionCodec(slow_keys), token="t", port=0, request_timeout=0.3)
    for s in (down, slow):
        s.start()
    try:
        with caplog.at_level(logging.INFO, logger="agent_worker.codec.audit"):
            assert post(down, "/decode", body, token="t")[0] == 503
            assert post(slow, "/decode", body, token="t")[0] == 504
            assert post(down, "/decode", {"payloads": [{"data": "!!"}]}, token="t")[0] == 400
        outcomes = [json.loads(r.message)["outcome"] for r in caplog.records]
        assert "timeout" in outcomes
    finally:
        for s in (down, slow):
            s.stop()


def test_openbao_timeouts_are_key_service_errors():
    """Review #9: a stalled OpenBao becomes KeyServiceUnavailable, not a raw TimeoutError."""
    import socket
    import threading

    from agent_worker.encryption import KeyServiceUnavailable

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held = []
    threading.Thread(target=lambda: held.append(listener.accept()), daemon=True).start()
    keys = OpenBaoTransit(f"http://127.0.0.1:{listener.getsockname()[1]}", "t", timeout=0.3)
    try:
        with pytest.raises(KeyServiceUnavailable):
            keys.unwrap("vault:v1:abc")
    finally:
        listener.close()


def test_cli_reads_the_compose_token_name(monkeypatch):
    """Review #6: the token set for the compose stack also reaches the CLI."""
    from agent_openbao import KubernetesLogin, current
    from agent_worker.cli import openbao_token

    for name in ("OPENBAO_TOKEN", "OPENBAO_TOKEN_FILE", "OPENBAO_K8S_ROLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENBAO_DEV_TOKEN", "from-compose")
    assert current(openbao_token()) == "from-compose"
    monkeypatch.setenv("OPENBAO_TOKEN", "explicit-env")
    assert current(openbao_token()) == "explicit-env"
    assert openbao_token("flag") == "flag"
    # On a cluster (#231): the pod's ServiceAccount, logged in as its role.
    monkeypatch.setenv("OPENBAO_ADDR", "http://bao:8200")
    monkeypatch.setenv("OPENBAO_K8S_ROLE", "worker")
    assert isinstance(openbao_token(), KubernetesLogin)


def test_anonymous_mode_is_localhost_only():
    codec = EncryptionCodec(InMemoryKeyService())
    with pytest.raises(ValueError):
        CodecServer(codec, token=None)
    with pytest.raises(ValueError):
        CodecServer(codec, token=None, allow_anonymous=True, host="0.0.0.0")  # noqa: S104


# --- real OpenBao (the local stack, and CI) --------------------------------------------------

BAO = os.environ.get("AGENT_BUILDER_OPENBAO_ADDR")
BAO_TOKEN = os.environ.get("AGENT_BUILDER_OPENBAO_TOKEN", "dev-root-token-local-only")


def bao(method, path, body=None):
    request = urllib.request.Request(
        f"{BAO}/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Vault-Token": BAO_TOKEN, "Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        text = response.read()
        return json.loads(text) if text else {}


@pytest.fixture
def transit_key():
    if not BAO:
        pytest.skip("set AGENT_BUILDER_OPENBAO_ADDR (e.g. http://127.0.0.1:8200) to test OpenBao")
    mounts = bao("GET", "sys/mounts")
    if "transit/" not in mounts.get("data", mounts):
        bao("POST", "sys/mounts/transit", {"type": "transit"})
    name = f"test-{uuid.uuid4().hex[:8]}"
    bao("POST", f"transit/keys/{name}", {"type": "aes256-gcm96"})
    return name


async def test_openbao_round_trip_and_rotation(transit_key):
    keys = OpenBaoTransit(BAO, BAO_TOKEN, key=transit_key)
    [old] = await EncryptionCodec(keys).encode([payload(SECRET)])
    assert old.metadata["encryption-key"].startswith(b"vault:v1:")
    bao("POST", f"transit/keys/{transit_key}/rotate")
    [new] = await EncryptionCodec(keys).encode([payload("after rotation")])
    assert new.metadata["encryption-key"].startswith(b"vault:v2:")
    assert await EncryptionCodec(keys).decode([old, new]) == [
        payload(SECRET),
        payload("after rotation"),
    ]


async def test_openbao_wrong_token_fails_clearly(transit_key):
    keys = OpenBaoTransit(BAO, "not-a-token", key=transit_key)
    with pytest.raises(Exception, match="OpenBao"):
        await EncryptionCodec(keys).encode([payload("x")])


async def test_strict_mode_handles_every_workflow_feature(env):
    """Strict decryption must not refuse anything Temporal itself produces:
    concurrency markers, update results, activity failures, reconciliation."""
    from worker_support import example, find

    connectors = FakeConnectors(
        {
            "list_overdue": {
                "invoices": [
                    {"invoice_id": "a", "amount_due": 1.0, "currency": "USD"},
                    {"invoice_id": "b", "amount_due": 2.0, "currency": "USD"},
                ]
            },
            "send": RuntimeError("worker died mid-call"),
        }
    )
    models = FakeModels({"draft": {"subject": SECRET, "body": SECRET}})
    async with running(
        env, spec_of("invoice-reminders"), models=models, connectors=connectors
    ) as e:
        run = await e.start({"customer_id": "c_1"})
        p = run.pending[0]
        run = await e.approve(
            run.execution_id,
            "approve",
            token=p["token"],
            decision="approved",
            approver="u",
            role="finance_manager",
            payload_hash=p["payload_hash"],
        )
        assert run.status is RunStatus.NEEDS_RECONCILIATION
        run = await e.reconcile(run.execution_id, "send", succeeded=True, output={"id": "m"})
        history = await env.client.get_workflow_handle(run.execution_id).fetch_history()
    assert run.output == {"status": "sent"}
    assert SECRET.encode() not in b"".join(ev.SerializeToString() for ev in history.events)

    # A node timeout: Temporal generates the timeout failure itself.
    import time as clock

    data = example("support-triage")
    find(data, "classify")["timeout_seconds"] = 1

    def slow(call):
        clock.sleep(3)
        return {"category": "other", "urgent": False}

    ex = {"models": FakeModels({"classify": slow}), "connectors": FakeConnectors()}
    async with running(env, spec_of(data), **ex) as e:
        run = await e.start({"message": "hi", "customer_email": SECRET})
    assert run.status is RunStatus.FAILED
    assert run.error["code"] == "execution_timed_out"
