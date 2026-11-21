"""An expired run authorisation renews only after a recheck (ADR 0012 §5, #141, #26).

Real Postgres and the Temporal test server. The run's authorisation is set relative to
the test server's own clock, which skips ahead in other tests.
"""

import os
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from worker_support import running, spec_of

from agent_engine import FakeConnectors, FakeModels, RunContext, RunStatus

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[3]
TRIAGE = {"message": "I was charged twice", "customer_email": "a@example.com"}


@pytest_asyncio.fixture
async def tenancy():
    from agent_connections import ConnectionService
    from agent_connections.secrets import InMemorySecretStore
    from agent_spec.catalog import load_catalog
    from platform_db import Database, connect, migrate

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    async with db.tenant(tenant) as conn:
        await conn.execute(
            "INSERT INTO principals (tenant_id, kind, external_id)"
            " VALUES (app_tenant(), 'user', 'alice')"
        )
        helpdesk = str(
            await conn.fetchval(
                """INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,
                       created_by, status) VALUES (app_tenant(), 'helpdesk', 'api_key',
                       'Helpdesk', 'alice', 'active') RETURNING id"""
            )
        )
        key = str(
            await conn.fetchval(
                """INSERT INTO api_keys (tenant_id, prefix, secret_sha256, name, grants,
                       created_by) VALUES (app_tenant(), 'abcdefabcdef', $1, 'bot', '{}', 'alice')
                   RETURNING id""",
                "0" * 64,
            )
        )
    catalog = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
    connections = ConnectionService(db, InMemorySecretStore(), catalog)
    yield {"db": db, "tenant": tenant, "helpdesk": helpdesk, "key": key, "connections": connections}
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def expiring(env, seconds):
    """`authorized_until`, on the test server's clock."""
    return (await env.get_current_time()).timestamp() + seconds


def context(tenancy, until, **kw):
    return RunContext(
        tenant_id=tenancy["tenant"],
        principal_id=kw.pop("principal_id", "alice"),
        connections={"helpdesk": tenancy["helpdesk"]},
        authorized_until=until,
        **kw,
    )


@asynccontextmanager
async def triage(env, tenancy, ctx, *, authorizer="real"):
    from agent_worker.authorization import Reauthorizer

    if authorizer == "real":
        authorizer = Reauthorizer(tenancy["db"], tenancy["connections"])
    executors = {
        "models": FakeModels({"classify": {"category": "billing", "urgent": True}}),
        "connectors": FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
    }
    async with running(
        env, spec_of("support-triage"), context=ctx, authorizer=authorizer, **executors
    ) as engine:
        yield engine, executors


def events(run):
    return [e.get("event") for e in run.trace]


async def test_an_expired_authorisation_still_valid_is_renewed(env, tenancy):
    async with triage(env, tenancy, context(tenancy, await expiring(env, -1))) as (engine, ex):
        run = await engine.start(TRIAGE)
    assert run.status is RunStatus.SUCCEEDED, run.error
    assert "authorization_renewed" in events(run)
    assert run.context["authorized_until"] > await expiring(env, 3000)  # another hour
    assert len(ex["connectors"].calls) == 1


async def stopped(run, ex):
    assert run.status is RunStatus.FAILED
    assert (run.error["code"], run.error["reason"]) == ("not_authorized", "authorization_lapsed")
    assert ex["connectors"].calls == []  # stopped before the call
    assert "file_ticket" not in run.journal  # nothing was dispatched, so nothing is uncertain
    return run.error["message"]


async def test_a_removed_member_s_run_stops_before_its_next_connector_call(env, tenancy):
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute("UPDATE principals SET removed_at = now() WHERE external_id = 'alice'")
    async with triage(env, tenancy, context(tenancy, await expiring(env, -1))) as (engine, ex):
        run = await engine.start(TRIAGE)
    assert "removed from the tenant" in await stopped(run, ex)


async def test_a_run_started_with_a_revoked_key_stops(env, tenancy):
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute("UPDATE api_keys SET revoked_at = now()")
    ctx = context(
        tenancy,
        await expiring(env, -1),
        principal_id=f"key:{tenancy['key']}",
        principal_kind="service",
        credential=tenancy["key"],
    )
    async with triage(env, tenancy, ctx) as (engine, ex):
        run = await engine.start(TRIAGE)
    assert "was revoked" in await stopped(run, ex)


async def test_a_run_whose_connection_was_revoked_stops(env, tenancy):
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        await conn.execute("UPDATE connections SET status = 'revoked'")
    async with triage(env, tenancy, context(tenancy, await expiring(env, -1))) as (engine, ex):
        run = await engine.start(TRIAGE)
    assert "helpdesk" in await stopped(run, ex)


async def test_an_authorisation_that_hasnt_expired_isnt_rechecked(env, tenancy):
    class Refusing:
        async def recheck(self, context):
            raise AssertionError("rechecked before it expired")

    ctx = context(tenancy, await expiring(env, 3600))
    async with triage(env, tenancy, ctx, authorizer=Refusing()) as (engine, _):
        run = await engine.start(TRIAGE)
    assert run.status is RunStatus.SUCCEEDED and "authorization_renewed" not in events(run)


async def test_a_worker_that_cant_recheck_never_renews(env, tenancy):
    async with triage(env, tenancy, context(tenancy, await expiring(env, -1)), authorizer=None) as (
        engine,
        ex,
    ):
        run = await engine.start(TRIAGE)
    assert "can't recheck" in await stopped(run, ex)


async def test_the_authorisation_expires_during_a_long_run(env, tenancy):
    """Valid at admission; removed while the run waits; stopped at the next call."""
    from agent_worker.authorization import Reauthorizer

    executors = {
        "models": FakeModels({"draft": lambda c: {"subject": "Invoice", "body": "."}}),
        "connectors": FakeConnectors(
            {
                "list_overdue": {
                    "invoices": [{"invoice_id": "i1", "amount_due": 1.0, "currency": "USD"}]
                },
                "send": {"sent": True},
            }
        ),
    }
    async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
        billing, mail = [
            str(
                await conn.fetchval(
                    """INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,
                           created_by, status) VALUES (app_tenant(), $1, 'api_key', $1, 'alice',
                           'active') RETURNING id""",
                    connector,
                )
            )
            for connector in ("billing", "example_mail")
        ]
    ctx = RunContext(
        tenant_id=tenancy["tenant"],
        principal_id="alice",
        connections={"billing": billing, "gmail": mail},
        authorized_until=await expiring(env, 3600),
    )
    async with running(
        env,
        spec_of("invoice-reminders"),
        context=ctx,
        authorizer=Reauthorizer(tenancy["db"], tenancy["connections"]),
        **executors,
    ) as engine:
        run = await engine.start({"customer_id": "c_1"})
        assert run.status is RunStatus.WAITING  # list_overdue ran: authorised then
        async with tenancy["db"].tenant(tenancy["tenant"]) as conn:
            await conn.execute("UPDATE principals SET removed_at = now()")
        await env.sleep(timedelta(hours=2))  # the authorisation expires meanwhile
        pending = run.pending[0]
        run = await engine.approve(
            run.execution_id,
            pending["instance"],
            token=pending["token"],
            decision="approved",
            approver="fin",
            role="finance_manager",
            payload_hash=pending["payload_hash"],
        )
    assert run.status is RunStatus.FAILED and run.error["reason"] == "authorization_lapsed"
    assert executors["connectors"].calls_for("send") == []  # the approved send never went out
    assert len(executors["connectors"].calls_for("list_overdue")) == 1
