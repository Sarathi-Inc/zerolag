"""One tenant can't read another's runs, memory, knowledge, connections or artifacts
(acceptance #21).

Acme gets one of everything; then everything is tried as Globex:

* **every tenant-owned table**, found from the database's catalog (so a table added later
  is covered too): none of Acme's rows can be read under Globex, nor written under it;
* **the API:** Acme's run, runs, agent, keys, webhooks and members are invisible;
* **the services:** Acme's connection, memories and knowledge sources are not found;
* **artifacts:** a payload written for one of Acme's runs can't be read for Globex's.

Temporal's own records are covered by `packages/worker/tests/test_context.py`
(`test_another_tenants_run_looks_missing`): another tenant's run looks missing.
"""

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_one_tenant_cannot_read_anything_of_another(gateway):
    from agent_connections import ConnectionNotFound, ConnectionService
    from agent_connections.secrets import InMemorySecretStore
    from agent_gateway.hooks import Webhooks
    from agent_gateway.runs import Runs
    from agent_worker.webhooks import DestinationPolicy
    from platform_db.deletion import tenant_tables
    from platform_db.knowledge import KnowledgeStore, SourceNotFound
    from platform_db.ledger import Ledger
    from platform_db.memory import MemoryStore
    from platform_db.runs import RunIndex

    db, client, issuer = gateway["db"], gateway["client"], gateway["issuer"]
    acme, globex = gateway["acme"], gateway["globex"]
    registry = gateway["app"].state.registry
    index = RunIndex(db)
    gateway["app"].state.runs = Runs(registry, None, index)  # reads go through the index first

    async def public(host, port):
        return ["93.184.216.34"]

    gateway["app"].state.webhooks = Webhooks(
        db, InMemorySecretStore(), DestinationPolicy(resolver=public)
    )
    alice = bearer(issuer.token(realm_access={"roles": ["owner", "admin", "publisher", "member"]}))
    gina = bearer(
        issuer.token(
            sub="gina",
            organization=["globex"],
            realm_access={"roles": ["owner", "admin", "operator", "member"]},
        )
    )

    # --- Acme: one of everything ------------------------------------------------------
    spec = yaml.safe_load((EXAMPLES / "support-triage.yaml").read_text())
    assert (await client.post("/v1/agents", headers=alice, json={"spec": spec})).status_code == 201
    key = (
        await client.post("/v1/api-keys", headers=alice, json={"name": "k", "roles": ["member"]})
    ).json()
    hook = await client.post(
        "/v1/webhooks",
        headers=alice,
        json={"url": "https://hooks.example.com/in", "events": ["run.finished"]},
    )
    assert hook.status_code == 201, hook.text
    connections = ConnectionService(db, InMemorySecretStore(), registry.catalog)
    connection = await connections.create_with_secret(
        acme,
        "alice-subject",
        connector_id="resend",
        display_name="Acme mail",
        credential={"api_key": "re_acme_key_0123456789"},
        shared=True,
    )
    memories = MemoryStore(db)
    await memories.write(
        acme,
        principal_id="alice-subject",
        agent_id="support-triage",
        category="preferences",
        content="Acme's customer prefers email",
        allowed_categories=["preferences"],
        retention_days=30,
    )
    source = await KnowledgeStore(db).create_source(
        acme, name="Acme handbook", created_by="alice-subject", allowed_principals=["*"]
    )
    run_id = f"exec_acme_{uuid.uuid4().hex[:8]}"
    await index.admit(
        acme,
        run_id,
        agent_id="support-triage",
        agent_version="1.0.0",
        principal_id="alice-subject",
        principal_kind="user",
        idempotency_key=None,
        deadline_at=datetime.now(UTC) + timedelta(hours=1),
    )
    await Ledger(db).grant(acme, 10, reason="isolation test")

    # --- every tenant table, from the catalog: nothing of Acme's under Globex ----------
    async with db.tenant(acme) as conn:
        tables = await tenant_tables(conn)
        acme_rows = {t: await conn.fetchval(f'SELECT count(*) FROM "{t}"') for t in tables}  # noqa: S608
    seeded = {t for t, n in acme_rows.items() if n}
    assert {
        "agents",
        "api_keys",
        "webhooks",
        "connections",
        "memories",
        "knowledge_sources",
        "runs",
        "ledger_entries",
        "principals",
    } <= seeded
    async with db.tenant(globex) as conn:
        for table in tables:
            visible = await conn.fetchval(
                f'SELECT count(*) FROM "{table}" WHERE tenant_id = $1',  # noqa: S608
                uuid.UUID(acme),
            )
            assert visible == 0, f"{table}: Globex can read {visible} of Acme's rows"
    with pytest.raises(Exception, match="row-level security"):
        async with db.tenant(globex) as conn:
            await conn.execute(
                "INSERT INTO principals (tenant_id, kind, external_id) VALUES ($1, 'user', 'x')",
                uuid.UUID(acme),
            )

    # --- the API, as Globex's owner -----------------------------------------------------
    assert (await client.get(f"/v1/runs/{run_id}", headers=gina)).status_code == 404
    assert (await client.get(f"/v1/runs/{run_id}/result", headers=gina)).status_code == 404
    assert (await client.post(f"/v1/runs/{run_id}/cancel", headers=gina)).status_code == 404
    assert (await client.get("/v1/runs", headers=gina)).json()["runs"] == []
    assert (await client.get("/v1/agents", headers=gina)).json()["agents"] == []
    assert (await client.get("/v1/agents/support-triage", headers=gina)).status_code == 404
    assert (await client.get("/v1/api-keys", headers=gina)).json()["keys"] == []
    assert (await client.delete(f"/v1/api-keys/{key['id']}", headers=gina)).status_code == 404
    assert (await client.get("/v1/webhooks", headers=gina)).json()["webhooks"] == []
    members = (await client.get("/v1/members", headers=gina)).json()["members"]
    assert "alice-subject" not in json.dumps(members)
    assert (await client.get("/v1/whoami", headers=bearer(key["key"]))).json()["tenant_id"] == acme

    # --- the services, for Globex ---------------------------------------------------------
    with pytest.raises(ConnectionNotFound):
        await connections.get(globex, "gina", str(connection.id))
    recalled = await memories.read(
        globex, principal_id="alice-subject", agent_id="support-triage", categories=["preferences"]
    )
    assert recalled == []
    with pytest.raises(SourceNotFound):
        await KnowledgeStore(db).get_source(globex, str(source.id))
    assert (await Ledger(db).balance(globex)).available == 0

    # --- artifacts: a payload of one of Acme's runs can't be read for Globex -------------
    from temporalio.api.common.v1 import Payload
    from temporalio.converter import WorkflowSerializationContext

    from agent_worker.ids import scoped_id
    from agent_worker.payloads import InMemoryObjectStore, OffloadingCodec, PayloadIntegrityError

    codec = OffloadingCodec(InMemoryObjectStore(), threshold=1024)

    def in_run_of(tenant):
        workflow_id = scoped_id("exec", tenant, uuid.uuid4().hex)
        return codec.with_context(
            WorkflowSerializationContext(namespace="ns", workflow_id=workflow_id)
        )

    [ref] = await in_run_of(acme).encode(
        [Payload(metadata={"encoding": b"binary/plain"}, data=b"x" * 5000)]
    )
    with pytest.raises(PayloadIntegrityError, match="another tenant"):
        await in_run_of(globex).decode([ref])
