"""Real connectors in agent runs (ADR 0009 §5-6, #101, acceptance #22 and #23).

The connector executor takes the connection from the run's trusted bindings, fetches
its credential inside the activity, and calls the piece runtime. Here the runtime is a
recording fake, except in the last test, which starts the real Node runtime.
"""

import asyncio
import base64
import json
import logging
import os
import shutil
import subprocess
import urllib.request
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
import yaml
from worker_support import running

from agent_connections import ConnectionService, InMemorySecretStore
from agent_engine import ConnectionRequired, ConnectorCall, NodeError, RunContext, RunStatus
from agent_spec import CanonicalError, parse_spec
from agent_spec.catalog import Catalog, load_catalog
from agent_worker.activities import AgentActivities
from agent_worker.connectors import OutcomeUnknown, PieceConnectors, PieceRuntimeClient
from agent_worker.journal import InMemoryOperationJournal, OperationStatus
from agent_worker.payloads import InMemoryObjectStore

ROOT = Path(__file__).resolve().parents[3]
DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
CATALOG = load_catalog(ROOT / "connectors" / "catalog")
PIECES = {"@activepieces/piece-resend": "resend"}
API_KEY = "re_live_key_never_in_history_0123456789"
EMAIL_ID = "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794"
STATUS = {"id": EMAIL_ID, "to": ["c@example.net"], "last_event": "delivered"}

SPEC = yaml.safe_load(
    """
schema_version: "0.2.0"
id: email-status
version: 1.0.0
metadata: { name: Email status, owner: tests }
contract:
  input:
    type: object
    required: [email_id]
    properties:
      email_id: { type: string }
      connection_id: { type: string }
  output:
    type: object
    required: [status]
    properties: { status: { type: string } }
connectors:
  mail:
    connector_id: resend
    version: 1.0.0
    actions: [emails.get]
permissions:
  connector_actions: [mail.emails.get]
retry_policies:
  throttled:
    max_attempts: 3
    initial_backoff_ms: 100
    max_backoff_ms: 1000
    jitter: false
    retryable_errors: [rate_limited]
limits:
  max_duration_seconds: 3600
  max_cost_credits: 1
  max_model_tokens: 1
  max_connector_calls: 5
  max_parallel_nodes: 1
  max_payload_bytes: 65536
  max_nesting_depth: 1
  max_expression_length: 200
  max_expression_depth: 8
workflow:
  nodes:
    - { id: start, type: start, on_success: get }
    - id: get
      type: connector
      connector: mail
      action: emails.get
      retry_policy: throttled
      input:
        email_id: { ref: input.email_id }
      output_schema:
        type: object
        required: [last_event]
        properties: { last_event: { type: string } }
      on_success: done
    - id: done
      type: end
      output:
        status: { ref: nodes.get.output.last_event }
"""
)


class FakeRuntime:
    """Records each request; answers from a script (or `answer` by default)."""

    def __init__(self, *answers):
        self.requests: list[dict] = []
        self.answers = list(answers)
        self.answer = {"ok": True, "output": STATUS, "files": []}

    async def run(self, body):
        self.requests.append(json.loads(json.dumps(body)))
        return self.answers.pop(0) if self.answers else self.answer


@pytest_asyncio.fixture
async def stack():
    from platform_db import Database, connect, migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    service = ConnectionService(db, InMemorySecretStore(), CATALOG)
    tenant = await db.create_tenant("Acme")
    other = await db.create_tenant("Globex")

    async def connection(tenant_id=tenant, principal="alice", key=API_KEY):
        return await service.create_with_secret(
            tenant_id,
            principal,
            connector_id="resend",
            display_name="Resend",
            credential={"api_key": key},
        )

    yield {"db": db, "service": service, "tenant": tenant, "other": other, "connection": connection}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def call(stack, connection_id, *, action="emails.get", side_effects=False, data=None, **kw):
    return ConnectorCall(
        execution_id="exec_1",
        node_id="get",
        instance="get",
        connector="mail",
        action=action,
        input=data or {"email_id": EMAIL_ID},
        idempotency_key="idem-1",
        side_effects=side_effects,
        attempt=1,
        tenant_id=stack["tenant"],
        principal_id=kw.pop("principal", "alice"),
        connector_id="resend",
        connector_version="1.0.0",
        connection_id=connection_id,
        **kw,
    )


def executor(stack, runtime, **kw):
    return PieceConnectors(
        catalog=kw.pop("catalog", CATALOG),
        connections=stack["service"],
        runtime=runtime,
        pieces=PIECES,
        **kw,
    )


# --- the executor ---------------------------------------------------------------------------


async def test_the_credential_goes_to_the_runtime_for_this_call_only(stack):
    c = await stack["connection"]()
    runtime = FakeRuntime()
    result = await executor(stack, runtime).run(call(stack, c.id))
    assert result.output == STATUS
    [sent] = runtime.requests
    assert sent["piece"] == "resend" and sent["action"] == "get_email_status"
    assert sent["credential"] == {"type": "api_key", "api_key": API_KEY}
    assert sent["egress"] == ["api.resend.com"]
    assert sent["props"] == {"email_id": EMAIL_ID}
    assert sent["call"]["tenant_id"] == stack["tenant"]


async def test_without_a_usable_binding_the_call_needs_a_connection(stack):
    mine = await stack["connection"]()
    theirs = await stack["connection"](principal="bob")
    elsewhere = await stack["connection"](tenant_id=stack["other"])
    for connection_id in [None, theirs.id, elsewhere.id, str(uuid.uuid4())]:
        with pytest.raises(NodeError) as exc:
            await executor(stack, FakeRuntime()).run(call(stack, connection_id))
        assert exc.value.code is CanonicalError.CONNECTION_REQUIRED
    await stack["service"].revoke(stack["tenant"], "alice", mine.id)
    with pytest.raises(NodeError) as exc:
        await executor(stack, FakeRuntime()).run(call(stack, mine.id))
    assert exc.value.code is CanonicalError.CONNECTION_REQUIRED


@pytest.mark.parametrize(
    "error",
    [
        {"code": "not_authenticated", "status": 401, "message": "the provider returned 401: no"},
        # Resend's own way of saying it, mapped by the catalog entry's override:
        {
            "code": "invalid_input",
            "status": 400,
            "message": "the provider returned 400: API key is invalid",
        },
    ],
)
async def test_a_rejected_credential_moves_the_connection_to_needs_reauth(stack, error):
    c = await stack["connection"]()
    runtime = FakeRuntime({"ok": False, "error": {**error, "retryable": False, "sent": True}})
    with pytest.raises(NodeError) as exc:
        await executor(stack, runtime).run(call(stack, c.id))
    assert exc.value.code is CanonicalError.NOT_AUTHENTICATED
    assert (await stack["service"].get(stack["tenant"], "alice", c.id)).status == "needs_reauth"
    with pytest.raises(NodeError) as again:  # the next call doesn't reach the runtime
        await executor(stack, runtime).run(call(stack, c.id))
    assert again.value.code is CanonicalError.NOT_AUTHENTICATED
    assert len(runtime.requests) == 1


async def test_rate_limits_carry_retry_after(stack):
    c = await stack["connection"]()
    error = {
        "code": "rate_limited",
        "status": 429,
        "message": "slow down",
        "retryable": True,
        "retry_after": 30,
        "sent": True,
    }
    with pytest.raises(NodeError) as exc:
        await executor(stack, FakeRuntime({"ok": False, "error": error})).run(call(stack, c.id))
    assert exc.value.code is CanonicalError.RATE_LIMITED and exc.value.retry_after == 30


@pytest.mark.parametrize(
    "error, unknown",
    [
        ({"code": "connector_error", "status": 502, "sent": True}, True),  # may have acted
        ({"code": "execution_timed_out", "sent": None}, True),  # may have acted
        ({"code": "connector_error", "sent": True}, True),  # e.g. a dropped connection
        ({"code": "invalid_input", "status": 422, "sent": True}, False),  # the provider said no
        ({"code": "connector_error", "sent": False}, False),  # nothing left the runtime
    ],
)
async def test_a_write_that_may_have_happened_is_an_unknown_outcome(stack, error, unknown):
    c = await stack["connection"]()
    runtime = FakeRuntime({"ok": False, "error": {"message": "x", "retryable": True, **error}})
    send = call(
        stack,
        c.id,
        action="emails.send",
        side_effects=True,
        data={
            "from": "a@example.com",
            "to": ["b@example.net"],
            "subject": "s",
            "content_type": "text",
            "content": "c",
        },
    )
    if unknown:
        with pytest.raises(OutcomeUnknown):
            await executor(stack, runtime).run(send)
    else:
        with pytest.raises(NodeError):
            await executor(stack, runtime).run(send)


@pytest.mark.parametrize(
    "message, outcome",
    [
        ("An API error occurred: token_revoked", CanonicalError.NOT_AUTHENTICATED),
        ("An API error occurred: channel_not_found", CanonicalError.INVALID_INPUT),
        ("socket hang up", None),  # no rule matches: it may have acted
    ],
)
async def test_an_override_without_a_status_is_the_providers_definite_answer(
    stack, message, outcome
):
    """Slack answers with HTTP 200 and ok: false; the piece throws without a status. A
    reviewed rule recognises the answer, so a write's outcome is known, not uncertain."""
    from agent_spec.catalog import ErrorOverride

    resend = CATALOG.get("resend", "1.0.0")
    rules = (
        ErrorOverride(contains="An API error occurred: token_revoked", code="not_authenticated"),
        ErrorOverride(contains="An API error occurred: ", code="invalid_input"),
    )
    catalog = Catalog([resend.model_copy(update={"errors": rules})])
    c = await stack["connection"]()
    error = {"code": "connector_error", "message": message, "retryable": False, "sent": True}
    send = call(
        stack,
        c.id,
        action="emails.send",
        side_effects=True,
        data={
            "from": "a@example.com",
            "to": ["b@example.net"],
            "subject": "s",
            "content_type": "text",
            "content": "c",
        },
    )
    runtime = FakeRuntime({"ok": False, "error": error})
    if outcome is None:
        with pytest.raises(OutcomeUnknown):
            await executor(stack, runtime, catalog=catalog).run(send)
        return
    with pytest.raises(NodeError) as exc:
        await executor(stack, runtime, catalog=catalog).run(send)
    assert exc.value.code is outcome
    status = (await stack["service"].get(stack["tenant"], "alice", c.id)).status
    assert status == ("needs_reauth" if outcome is CanonicalError.NOT_AUTHENTICATED else "active")


async def test_an_unknown_write_outcome_is_journaled_as_uncertain_not_failed(stack):
    from temporalio.exceptions import ApplicationError

    c = await stack["connection"]()
    runtime = FakeRuntime(
        {
            "ok": False,
            "error": {"code": "connector_error", "status": 503, "message": "x", "sent": True},
        }
    )
    journal = InMemoryOperationJournal()
    activities = AgentActivities(connectors=executor(stack, runtime), journal=journal)
    send = call(
        stack, c.id, action="emails.send", side_effects=True, data={"from": "a@example.com"}
    )
    with pytest.raises(ApplicationError) as exc:
        await activities.run_connector(send)
    assert exc.value.type == "UncertainOutcome"
    [op] = journal.operations.values()
    assert op.status is OperationStatus.UNCERTAIN
    with pytest.raises(ApplicationError):  # a retry doesn't resend it
        await activities.run_connector(send)
    assert len(runtime.requests) == 1


async def test_the_idempotency_key_goes_to_pieces_that_take_one(stack):
    c = await stack["connection"]()
    entry = CATALOG.get("resend", "1.0.0")
    action = entry.actions["emails.get"].model_copy(update={"idempotency_prop": "idempotency_key"})
    catalog = Catalog(
        [entry.model_copy(update={"actions": {**entry.actions, "emails.get": action}})]
    )
    runtime = FakeRuntime()
    await executor(stack, runtime, catalog=catalog).run(call(stack, c.id))
    assert runtime.requests[0]["props"]["idempotency_key"] == "idem-1"


async def test_files_land_under_the_tenant_prefix(stack):
    c = await stack["connection"]()
    objects = InMemoryObjectStore()
    runtime = FakeRuntime(
        {
            "ok": True,
            "output": {"id": "x", "attachment": "agent-builder-file://0/report.pdf"},
            "files": [{"name": "report.pdf", "data": base64.b64encode(b"%PDF").decode()}],
        }
    )
    result = await executor(stack, runtime, objects=objects).run(call(stack, c.id))
    key = result.output["attachment"]
    assert key == f"tenants/{stack['tenant']}/connector-files/exec_1/get/0-report.pdf"
    assert objects.get(key) == b"%PDF"


async def test_a_provider_that_echoes_the_credential_doesnt_leak_it(stack):
    c = await stack["connection"]()
    echo = {"ok": True, "output": {"id": "x", "debug": f"used key {API_KEY}"}, "files": []}
    result = await executor(stack, FakeRuntime(echo)).run(call(stack, c.id))
    assert API_KEY not in json.dumps(result.output)
    error = {
        "ok": False,
        "error": {
            "code": "invalid_input",
            "status": 422,
            "message": f"bad {API_KEY}",
            "sent": True,
        },
    }
    with pytest.raises(NodeError) as exc:
        await executor(stack, FakeRuntime(error)).run(call(stack, c.id))
    assert API_KEY not in str(exc.value)


# --- end to end on Temporal ------------------------------------------------------------


async def test_admission_checks_every_binding(env, stack):
    """Acceptance #22: only a connection of this tenant and principal, for the right
    connector and active, can be bound; nothing else can name one."""
    spec = parse_spec(SPEC)
    mine = await stack["connection"]()
    theirs = await stack["connection"](principal="bob")
    elsewhere = await stack["connection"](tenant_id=stack["other"])
    ctx = lambda bindings: RunContext(stack["tenant"], "alice", connections=bindings)  # noqa: E731
    async with running(env, spec, connectors=executor(stack, FakeRuntime())) as engine:
        for bindings, message in [
            ({}, "needs a connection"),
            ({"mail": theirs.id}, "no usable connection"),
            ({"mail": elsewhere.id}, "no usable connection"),
            ({"mail": mine.id, "other": mine.id}, "doesn't use"),
        ]:
            engine.context, engine.connections = ctx(bindings), stack["service"]
            with pytest.raises(ConnectionRequired, match=message):
                await engine.start({"email_id": EMAIL_ID})
        engine.context = ctx({"mail": mine.id})
        run = await engine.start({"email_id": EMAIL_ID})
        assert run.status is RunStatus.SUCCEEDED and run.output == {"status": "delivered"}


async def test_a_connection_id_in_the_input_changes_nothing(env, stack):
    spec = parse_spec(SPEC)
    mine = await stack["connection"]()
    theirs = await stack["connection"](principal="bob", key="re_bobs_key_0123456789")
    runtime = FakeRuntime()
    ctx = RunContext(stack["tenant"], "alice", connections={"mail": mine.id})
    async with running(env, spec, context=ctx, connectors=executor(stack, runtime)) as engine:
        run = await engine.start({"email_id": EMAIL_ID, "connection_id": theirs.id})
    assert run.status is RunStatus.SUCCEEDED
    assert [r["credential"]["api_key"] for r in runtime.requests] == [API_KEY]


async def test_the_credential_never_reaches_history_traces_or_logs(env, stack, caplog):
    """Acceptance #23, on Temporal: the key reaches the runtime and nothing else."""
    caplog.set_level(logging.DEBUG)
    spec = parse_spec(SPEC)
    c = await stack["connection"]()
    runtime = FakeRuntime()
    ctx = RunContext(stack["tenant"], "alice", connections={"mail": c.id})
    async with running(env, spec, context=ctx, connectors=executor(stack, runtime)) as engine:
        run = await engine.start({"email_id": EMAIL_ID})
        history = await env.client.get_workflow_handle(run.execution_id).fetch_history()
    assert run.status is RunStatus.SUCCEEDED
    assert runtime.requests[0]["credential"]["api_key"] == API_KEY  # it did travel, there
    from agent_worker.payloads import iter_payloads

    # Every payload of every event, decoded: inputs, results, failures, memos, signals.
    payloads = [p.data.decode() for e in history.events for p in iter_payloads(e)]
    assert payloads
    everything = [*payloads, history.to_json(), run.to_json(), caplog.text]
    for text in everything:
        assert API_KEY not in text
    # The control: the connection is named in the call's payload; the credential is not.
    assert any(c.id in text for text in payloads)


async def test_a_retry_after_is_honoured(env, stack):
    spec = parse_spec(SPEC)
    c = await stack["connection"]()
    error = {
        "code": "rate_limited",
        "status": 429,
        "message": "slow down",
        "retryable": True,
        "retry_after": 3,  # real seconds: the test server doesn't skip ahead while we poll
        "sent": True,
    }
    runtime = FakeRuntime({"ok": False, "error": error})
    ctx = RunContext(stack["tenant"], "alice", connections={"mail": c.id})
    async with running(env, spec, context=ctx, connectors=executor(stack, runtime)) as engine:
        run = await engine.start({"email_id": EMAIL_ID})
    assert run.status is RunStatus.SUCCEEDED and len(runtime.requests) == 2
    [retry] = [e for e in run.trace if e.get("event") == "retrying"]
    assert retry["delay"] >= 3  # the policy alone would wait at most 1 second


# --- against the real piece runtime ----------------------------------------------------

TEST_PIECE = """
const actions = {
  get_email_status: {
    name: 'get_email_status', requireAuth: true,
    props: { email_id: { type: 'SHORT_TEXT', required: true } },
    async run(ctx) {
      const { email_id } = ctx.propsValue;
      return { id: email_id, last_event: 'delivered', key_length: ctx.auth.secret_text.length };
    },
  },
};
exports.resend = {
  displayName: 'Resend (test)', auth: { type: 'SECRET_TEXT' },
  _actions: actions, _triggers: {}, actions: () => actions,
};
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
async def test_against_the_real_runtime(stack, tmp_path):
    import hashlib

    (tmp_path / "resend-test.cjs").write_text(TEST_PIECE)
    lock = tmp_path / "pieces.lock"
    lock.write_text(
        json.dumps(
            {
                "pieces": {
                    "resend": {
                        "package": "@activepieces/piece-resend",
                        "version": "test",
                        "bundle": "resend-test.cjs",
                        "sha256": hashlib.sha256(TEST_PIECE.encode()).hexdigest(),
                    }
                }
            }
        )
    )
    token = uuid.uuid4().hex
    port = 18000 + os.getpid() % 1000
    server = subprocess.Popen(  # noqa: S603
        ["node", str(ROOT / "runtime" / "piece-runtime" / "src" / "server.js")],  # noqa: S607
        env={
            **os.environ,
            "PIECE_RUNTIME_TOKEN": token,
            "PIECE_RUNTIME_PORT": str(port),
            "PIECES_LOCK": str(lock),
            "PIECES_DIR": str(tmp_path),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1).read()
                break
            except OSError:
                await asyncio.sleep(0.1)
        c = await stack["connection"]()
        connectors = executor(stack, PieceRuntimeClient(f"http://127.0.0.1:{port}", token))
        result = await connectors.run(call(stack, c.id))
        assert result.output == {
            "id": EMAIL_ID,
            "last_event": "delivered",
            "key_length": len(API_KEY),
        }
        bad = executor(
            stack, PieceRuntimeClient(f"http://127.0.0.1:{port}", "wrong-token-0000000000")
        )
        with pytest.raises(NodeError, match="refused the call"):
            await bad.run(call(stack, c.id))
    finally:
        server.terminate()
        logs = server.communicate(timeout=5)[0].decode()
    assert API_KEY not in logs and '"tenant_id"' in logs


# --- in the run's sandbox (ADR 0010 §7, #115) -----------------------------------------

PACKAGE = "registry.example/acme/email-status@sha256:" + "a" * 64


class FakeSandboxes:
    """The launcher's client: one runtime per run, and a record of what was asked."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.asked: list[tuple] = []
        self.released: list[tuple] = []

    async def runtime_for(self, tenant_id, execution_id, package):
        self.asked.append((tenant_id, execution_id, package))
        return self.runtime

    async def release(self, tenant_id, execution_id):
        self.released.append((tenant_id, execution_id))


async def test_with_sandboxes_a_piece_runs_in_the_runs_sandbox(stack):
    c = await stack["connection"]()
    shared, inside = FakeRuntime(), FakeRuntime()
    sandboxes = FakeSandboxes(inside)
    result = await executor(stack, shared, sandboxes=sandboxes).run(
        call(stack, c.id, package=PACKAGE)
    )
    assert result.output == STATUS
    assert sandboxes.asked == [(stack["tenant"], "exec_1", PACKAGE)]
    assert shared.requests == [] and len(inside.requests) == 1
    assert inside.requests[0]["credential"] == {"type": "api_key", "api_key": API_KEY}


async def test_with_sandboxes_a_run_without_a_package_runs_no_piece(stack):
    c = await stack["connection"]()
    shared, sandboxes = FakeRuntime(), FakeSandboxes(FakeRuntime())
    with pytest.raises(NodeError, match="no package") as err:
        await executor(stack, shared, sandboxes=sandboxes).run(call(stack, c.id))
    assert err.value.code is CanonicalError.INTERNAL_ERROR
    assert shared.requests == [] and sandboxes.asked == []


def gateway_answering(status, body):
    """A stand-in for the sandbox gateway that answers every call the same way."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/sandboxes/{'0' * 24}"


SEND = {
    "from": "a@example.com",
    "to": ["b@example.net"],
    "subject": "s",
    "content_type": "text",
    "content": "c",
}


async def test_a_sandbox_lost_mid_write_is_an_unknown_outcome(stack):
    c = await stack["connection"]()
    server, url = gateway_answering(502, {"error": "the sandbox went away mid-call"})
    try:
        send = call(stack, c.id, action="emails.send", side_effects=True, data=SEND)
        with pytest.raises(OutcomeUnknown):
            await executor(stack, PieceRuntimeClient(url, "t" * 20)).run(send)
    finally:
        server.shutdown()


async def test_a_sandbox_never_reached_is_a_definite_failure(stack):
    c = await stack["connection"]()
    server, url = gateway_answering(503, {"error": "sandbox unavailable", "sent": False})
    try:
        send = call(stack, c.id, action="emails.send", side_effects=True, data=SEND)
        with pytest.raises(NodeError, match="unavailable") as err:
            await executor(stack, PieceRuntimeClient(url, "t" * 20)).run(send)
        assert err.value.code is CanonicalError.CONNECTOR_ERROR  # retryable: nothing was sent
    finally:
        server.shutdown()


async def test_a_run_from_a_package_records_it_and_releases_its_sandbox(env, stack):
    c = await stack["connection"]()
    sandboxes = FakeSandboxes(FakeRuntime())
    context = RunContext(stack["tenant"], "alice", connections={"mail": c.id})
    async with running(
        env,
        parse_spec(SPEC),
        context=context,
        connectors=executor(stack, FakeRuntime(), sandboxes=sandboxes),
        sandboxes=sandboxes,
    ) as engine:
        engine.package = PACKAGE
        run = await engine.start({"email_id": EMAIL_ID})
        # The record settles first; let the final release activity finish before the
        # worker stops, or the test server holds time skipping until it times out.
        await env.client.get_workflow_handle(run.execution_id).result()
    assert run.status is RunStatus.SUCCEEDED
    assert run.package == PACKAGE
    admitted = next(e for e in run.trace if e["event"] == "admitted")
    assert admitted["package"] == PACKAGE
    assert sandboxes.asked == [(stack["tenant"], run.execution_id, PACKAGE)]
    assert sandboxes.released == [(stack["tenant"], run.execution_id)]  # once, at the end
