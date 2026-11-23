"""Connection steps for the API, run on the worker (#216): through Temporal, with the
caller's error codes intact, and no credential in the workflow's history."""

import os
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packages" / "connections" / "tests"))
from oauth_provider import CLIENT_ID, CLIENT_SECRET, Provider  # noqa: E402

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
REDIRECT = "http://localhost:3000/connections/callback"


@pytest_asyncio.fixture
async def steps(env):
    from agent_connections import (
        ConnectionService,
        InMemorySecretStore,
        OAuthApp,
        SecretOAuthApps,
    )
    from agent_spec.catalog import Catalog, CatalogEntry
    from agent_worker.connection_ops import (
        ConnectionActivities,
        TemporalConnectionOps,
        build_connections_worker,
    )
    from platform_db import Database, connect, migrate

    provider = Provider()
    mail = CatalogEntry.model_validate(
        {
            "connector_id": "mail",
            "version": "1.0.0",
            "kind": "fake",
            "title": "Mail",
            "auth": "oauth2",
            "scopes": ["mail.read"],
            "oauth2": {
                "authorization_url": f"{provider.url}/authorize",
                "token_url": f"{provider.url}/token",
                "revocation_url": f"{provider.url}/revoke",
            },
            "actions": {"messages.list": {"description": "List.", "writes": False}},
        }
    )
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    store = InMemorySecretStore()
    await SecretOAuthApps(store).put("mail", OAuthApp(CLIENT_ID, CLIENT_SECRET))
    service = ConnectionService(db, store, Catalog([mail]))
    queue = f"connections-{uuid.uuid4().hex[:8]}"
    async with build_connections_worker(
        env.client, ConnectionActivities(service), task_queue=queue
    ):
        yield {
            "ops": TemporalConnectionOps(env.client, task_queue=queue),
            "tenant": tenant,
            "provider": provider,
            "store": store,
            "client": env.client,
        }
    provider.close()
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def who(steps, **more):
    return {"tenant_id": steps["tenant"], "principal_id": "alice", "admin": False, **more}


async def test_a_sign_in_runs_on_the_worker_and_its_history_holds_no_token(steps):
    ops = steps["ops"]
    begun = await ops(
        "begin_oauth",
        who(steps, connector_id="mail", display_name="Mail", redirect_uri=REDIRECT),
    )
    assert begun["connection"]["status"] == "pending"
    code, state = steps["provider"].authorize(begun["authorize_url"])
    done = await ops("complete_oauth", who(steps, state=state, code=code))
    connection = done["connection"]
    assert connection["status"] == "active"
    secret = await steps["store"].read(f"{steps['tenant']}/{connection['id']}")
    token = secret["access_token"]

    # Every step's workflow is the tenant's (deletion finds it), and none saw a token.
    from agent_worker.ids import tenant_of

    assert len(STARTED) == 2
    for workflow_id in STARTED:
        assert tenant_of(workflow_id) == steps["tenant"]
        history = await steps["client"].get_workflow_handle(workflow_id).fetch_history()
        text = history.to_json()
        assert token not in text and secret["refresh_token"] not in text
        assert "verifier" not in text


STARTED: list[str] = []


@pytest.fixture(autouse=True)
def record_ids(monkeypatch):
    """Remember each step's workflow ID, to read its history."""
    from agent_worker import connection_ops

    real = connection_ops.scoped_id
    STARTED.clear()

    def recording(*args):
        STARTED.append(real(*args))
        return STARTED[-1]

    monkeypatch.setattr(connection_ops, "scoped_id", recording)


async def test_a_refusal_comes_back_with_its_code(steps):
    from agent_connections import ConnectionOpFailed

    with pytest.raises(ConnectionOpFailed) as refused:
        await steps["ops"]("revoke", who(steps, connection_id=str(uuid.uuid4())))
    assert refused.value.code == "not_found"
    with pytest.raises(ConnectionOpFailed) as stale:
        await steps["ops"]("complete_oauth", who(steps, state="nope", code="nope"))
    assert stale.value.code == "authorization_invalid"
    with pytest.raises(ConnectionOpFailed) as unknown:
        await steps["ops"](
            "begin_oauth",
            who(steps, connector_id="crm", display_name="CRM", redirect_uri=REDIRECT),
        )
    assert unknown.value.code == "invalid"
