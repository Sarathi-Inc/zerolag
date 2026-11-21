"""Connector tokens never reach prompts, logs, traces or run records (acceptance #23).

A connection's API key is a canary. The piece runtime (a fake, the worst case) echoes
it back in its output, or in its error. It must turn up nowhere: not in a model's
prompt, the run's output, error, journal or trace, any log line, or Temporal's history.
"""

import json
import logging
import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from worker_support import running

from agent_engine import FakeModels, RunContext, RunStatus
from agent_spec import parse_spec

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[3]
CANARY = "re_canary_" + uuid.uuid4().hex  # a Resend-style API key, unique to this run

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


class EchoingRuntime:
    """A piece runtime that hands the credential straight back: the worst case."""

    def __init__(self, fail=False):
        self.fail, self.bodies = fail, []

    async def run(self, body):
        self.bodies.append(body)
        key = body["credential"]["api_key"]
        logging.getLogger("piece-runtime").debug("got %s", body)  # a careless runtime log
        if self.fail:
            return {
                "ok": False,
                "error": {"status": 500, "message": f"upstream: bad key {key}", "sent": False},
            }
        return {
            "ok": True,
            "output": {"id": "em_1", "subject": f"your key is {key}", "last_event": "delivered"},
        }


@pytest_asyncio.fixture
async def connected():
    from agent_connections import ConnectionService
    from agent_connections.secrets import InMemorySecretStore
    from agent_spec.catalog import load_catalog
    from platform_db import Database, connect, migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    catalog = load_catalog(ROOT / "connectors" / "catalog")
    service = ConnectionService(db, InMemorySecretStore(), catalog)
    connection = await service.create_with_secret(
        tenant, "alice", connector_id="resend", display_name="Mail", credential={"api_key": CANARY}
    )
    yield {
        "db": db,
        "tenant": tenant,
        "catalog": catalog,
        "service": service,
        "connection": str(connection.id),
    }
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def run_with(env, connected, runtime, caplog):
    from agent_worker.connectors import CatalogConnectors

    connectors = CatalogConnectors(
        catalog=connected["catalog"],
        connections=connected["service"],
        runtime=runtime,
        pieces={"@activepieces/piece-resend": "resend"},
    )
    models = FakeModels({"summarise": {"summary": "It was delivered."}})
    ctx = RunContext(
        tenant_id=connected["tenant"],
        principal_id="alice",
        connections={"mail": connected["connection"]},
    )
    with caplog.at_level(logging.DEBUG):
        async with running(
            env, parse_spec(SPEC), context=ctx, models=models, connectors=connectors
        ) as engine:
            run = await engine.start({"email_id": "em_1"})
            history = await env.client.get_workflow_handle(run.execution_id).fetch_history()
    raw = b"".join(e.SerializeToString() for e in history.events)
    return run, models, raw


def nowhere(run, models, raw, caplog):
    assert CANARY not in json.dumps(
        {"output": run.output, "error": run.error, "journal": run.journal, "trace": run.trace},
        default=str,
    )
    assert CANARY not in json.dumps([repr(c) for c in models.calls])  # never in a prompt
    assert CANARY.encode() not in raw  # nor anywhere in Temporal's history
    leaked = [r.name for r in caplog.records if CANARY in r.getMessage()]
    assert leaked in ([], ["piece-runtime"])  # only the fake runtime's own careless line


async def test_a_token_a_connector_echoes_back_goes_nowhere(env, connected, caplog):
    runtime = EchoingRuntime()
    run, models, raw = await run_with(env, connected, runtime, caplog)
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert runtime.bodies[0]["credential"]["api_key"] == CANARY  # it was used...
    assert "[redacted]" in json.dumps(models.calls[0].input)  # ...and scrubbed before the model
    nowhere(run, models, raw, caplog)


async def test_a_token_in_a_connector_error_goes_nowhere(env, connected, caplog):
    run, models, raw = await run_with(env, connected, EchoingRuntime(fail=True), caplog)
    assert run.status is RunStatus.FAILED and "[redacted]" in json.dumps(run.error)
    assert models.calls == []
    nowhere(run, models, raw, caplog)
