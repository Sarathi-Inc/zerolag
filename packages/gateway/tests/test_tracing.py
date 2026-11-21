"""One trace across every service (technical guide §17, #38, acceptance #38).

A run through the gateway, Temporal (with its tracing interceptor), a worker, the model
proxy and the piece runtime. Every service is real except the model provider and the
runtime, which are local stand-ins that record what they're sent.
"""

import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
PROXY_TOKEN = "model-proxy-test-token-" + uuid.uuid4().hex
RUNTIME_TOKEN = "piece-runtime-test-token-" + uuid.uuid4().hex
CONNECTION_KEY = "re_canary_" + uuid.uuid4().hex

SPEC = {
    "schema_version": "0.2.0",
    "id": "email-status",
    "version": "1.0.0",
    "metadata": {
        "name": "Email status",
        "description": "Check an email and summarise it.",
        "owner": "team-test",
    },
    "contract": {
        "input": {
            "type": "object",
            "required": ["email_id"],
            "properties": {"email_id": {"type": "string"}},
            "additionalProperties": False,
        },
        "output": {
            "type": "object",
            "required": ["summary"],
            "properties": {"summary": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    "models": {"writer": {"provider": "example_provider", "model_id": "example-small-2026-01-01"}},
    "connectors": {
        "mail": {"connector_id": "resend", "version": "1.0.0", "actions": ["emails.get"]}
    },
    "permissions": {"connector_actions": ["mail.emails.get"], "side_effects": False},
    "limits": {
        "max_duration_seconds": 120,
        "max_cost_credits": 2,
        "max_model_tokens": 2000,
        "max_connector_calls": 2,
        "max_parallel_nodes": 1,
        "max_payload_bytes": 65536,
        "max_nesting_depth": 1,
        "max_expression_length": 200,
        "max_expression_depth": 8,
    },
    "workflow": {
        "nodes": [
            {"id": "start", "type": "start", "on_success": "check"},
            {
                "id": "check",
                "type": "connector",
                "connector": "mail",
                "action": "emails.get",
                "input": {"email_id": {"ref": "input.email_id"}},
                "output_schema": {"type": "object"},
                "on_success": "summarise",
            },
            {
                "id": "summarise",
                "type": "model",
                "model": "writer",
                "instructions": "Summarise this email's delivery status in one sentence.",
                "input": {"status": {"ref": "nodes.check.output"}},
                "output_schema": {
                    "type": "object",
                    "required": ["summary"],
                    "properties": {"summary": {"type": "string"}},
                },
                "max_output_tokens": 100,
                "on_success": "done",
            },
            {
                "id": "done",
                "type": "end",
                "output": {"summary": {"ref": "nodes.summarise.output.summary"}},
            },
        ]
    },
}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture(scope="module")
def spans():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from agent_telemetry import setup

    exporter = InMemorySpanExporter()
    setup("agent-builder-tests", exporter=exporter)
    return exporter


@pytest.fixture
def provider():
    """A scripted OpenAI-compatible model provider."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            answer = {
                "choices": [{"message": {"content": json.dumps({"summary": "Delivered."})}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5},
            }
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            return

    server, url = serve(Handler)
    yield url
    server.shutdown()


@pytest.fixture
def runtime():
    """The piece runtime's stand-in: records the headers of each call."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append({"headers": dict(self.headers), "body": body})
            data = json.dumps({"ok": True, "output": {"id": "em_1", "last_event": "delivered"}})
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data.encode())

        def log_message(self, *args):
            return

    server, url = serve(Handler)
    yield {"url": url, "received": received}
    server.shutdown()


@pytest_asyncio.fixture(scope="module")
async def temporal():
    from temporalio.testing import WorkflowEnvironment

    from agent_worker.client import register_search_attributes

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await register_search_attributes(env.client)
        # The platform's own client (connect_client), which carries the tracing interceptor.
        from agent_worker.cli import connect_client

        target = env.client.service_client.config.target_host
        yield await connect_client(target, env.client.namespace)


async def test_one_trace_follows_a_run_through_every_service(
    gateway, temporal, spans, provider, runtime
):
    from agent_connections import ConnectionService
    from agent_connections.secrets import InMemorySecretStore
    from agent_gateway.runs import Runs
    from agent_model_proxy import ModelCatalog
    from agent_model_proxy.service import Secrets, make_handler
    from agent_worker import build_worker
    from agent_worker.connectors import CatalogConnectors, PieceRuntimeClient
    from agent_worker.models import ProxyModels
    from platform_db.runs import RunIndex

    registry = gateway["app"].state.registry
    catalog = ModelCatalog.parse(
        {
            "providers": {"example_provider": {"type": "openai_compatible", "base_url": provider}},
            "models": [
                {
                    "provider": "example_provider",
                    "model_id": "example-small-2026-01-01",
                    "served_model": "scripted",
                    "context_window": 8192,
                    "max_output_tokens": 512,
                }
            ],
        }
    )
    proxy, proxy_url = serve(make_handler(catalog, Secrets(None, None), PROXY_TOKEN))
    connections = ConnectionService(gateway["db"], InMemorySecretStore(), registry.catalog)
    connection = await connections.create_with_secret(
        gateway["acme"],
        "alice-subject",
        connector_id="resend",
        display_name="Mail",
        credential={"api_key": CONNECTION_KEY},
    )
    client, issuer = gateway["client"], gateway["issuer"]
    alice = bearer(issuer.token(realm_access={"roles": ["owner", "admin", "member"]}))
    assert (await client.post("/v1/agents", headers=alice, json={"spec": SPEC})).status_code == 201
    bound = await client.put(
        "/v1/agents/email-status/bindings",
        headers=alice,
        json={"bindings": {"mail": str(connection.id)}},
    )
    assert bound.status_code == 200, bound.text

    queue = f"q-{uuid.uuid4().hex[:8]}"
    index = RunIndex(gateway["db"])
    gateway["app"].state.runs = Runs(
        registry, temporal, index, task_queue=queue, rate_card=registry.rates
    )
    connectors = CatalogConnectors(
        catalog=registry.catalog,
        connections=connections,
        runtime=PieceRuntimeClient(runtime["url"], RUNTIME_TOKEN),
        pieces={"@activepieces/piece-resend": "resend"},
    )
    spans.clear()
    try:
        async with build_worker(
            temporal,
            task_queue=queue,
            models=ProxyModels(proxy_url, PROXY_TOKEN),
            connectors=connectors,
            runs=index,
            max_cached_workflows=0,
        ):
            made = await client.post(
                "/v1/agents/email-status/runs", headers=alice, json={"input": {"email_id": "em_1"}}
            )
            assert made.status_code == 201, made.text
            run = made.json()
            assert run["status"] == "succeeded", run
            await temporal.get_workflow_handle(run["id"]).result()
    finally:
        proxy.shutdown()

    finished = spans.get_finished_spans()
    request = next(s for s in finished if s.name == "POST /v1/agents/{agent_id}/runs")
    trace_id = request.context.trace_id
    assert made.headers["X-Trace-ID"] == format(trace_id, "032x")  # for support
    in_trace = [s for s in finished if s.context.trace_id == trace_id]
    names = {s.name for s in in_trace}

    def first(prefix):
        found = [s for s in in_trace if s.name.startswith(prefix)]
        assert found, f"no {prefix!r} span in the trace; it has {sorted(names)}"
        return found[0]

    assert not any(n.startswith(("QueryWorkflow:", "HandleQuery:")) for n in names)  # no polls
    started = first("StartWorkflow:")
    workflow = first("RunWorkflow:")
    model = next(s for s in in_trace if s.name == "RunActivity:agent.model")
    connector = next(s for s in in_trace if s.name == "RunActivity:agent.connector")
    proxied = first("model.complete")

    # The gateway's request span names the run; every other span is in its trace.
    assert request.attributes["tenant.id"] == gateway["acme"]
    assert request.attributes["execution.id"] == run["id"]
    assert request.attributes["agent.id"] == "email-status"
    assert request.attributes["agent.version"] == "1.0.0"
    assert started.parent is not None and workflow is not None
    for span, node in ((model, "summarise"), (connector, "check"), (proxied, "summarise")):
        assert span.attributes["tenant.id"] == gateway["acme"], span.name
        assert span.attributes["execution.id"] == run["id"], span.name
        assert span.attributes["node.id"] == node, span.name
    for span in (model, connector):
        assert span.attributes["agent.id"] == "email-status", span.name
        assert span.attributes["outcome"] == "succeeded", span.name
    assert model.attributes["model.tokens"] == 35
    assert connector.attributes["connector.action"] == "emails.get"
    assert proxied.attributes["model.provider"] == "example_provider"
    assert proxied.resource.attributes["service.name"]  # set, in production per service

    # The connector runtime got the same trace (it logs the trace ID with each call).
    [call] = runtime["received"]
    traceparent = call["headers"].get("traceparent") or call["headers"].get("Traceparent")
    assert traceparent and traceparent.split("-")[1] == format(trace_id, "032x")

    # And no credential is in any span (#23).
    everything = json.dumps(
        [{"name": s.name, "attributes": dict(s.attributes or {})} for s in finished], default=str
    )
    for secret in (CONNECTION_KEY, PROXY_TOKEN, RUNTIME_TOKEN, alice["Authorization"][7:]):
        assert secret not in everything
