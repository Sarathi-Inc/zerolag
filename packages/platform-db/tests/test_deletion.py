"""Deleting tenants and users, and retention: the database side (#82)."""

import os
import uuid

import pytest
import pytest_asyncio

from platform_db import Database, TenantUnavailable, connect, migrate
from platform_db.deletion import Deletion, RetentionPolicy, tenant_tables
from platform_db.memory import MemoryStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)
VECTOR = "[" + ",".join(["0.1"] * 768) + "]"


@pytest_asyncio.fixture
async def db():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    database = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    yield database
    await database.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def populate(db, tenant, principal="alice", *, source_readers=("*",), created_by="admin"):
    """One row in every tenant-owned table."""
    async with db.tenant(tenant) as conn:
        await conn.execute(
            "INSERT INTO principals (tenant_id, kind, external_id) VALUES ($1, 'user', $2)",
            tenant,
            principal,
        )
        # A trigger they own, and one of its firings (ADR 0018).
        await trigger(conn, tenant, principal, name=f"t_{principal}")
        # A conversation of theirs, with a message (ADR 0020).
        conversation = f"cnv_{uuid.uuid4().hex}"
        await conn.execute(
            "INSERT INTO conversations (tenant_id, id, agent_id, agent_version, owner_id,"
            " channel, expires_at) VALUES ($1, $2, 'chat', '1.0.0', $3, 'api',"
            " now() + interval '30 days')",
            tenant,
            conversation,
            principal,
        )
        await conn.execute(
            "INSERT INTO conversation_messages (tenant_id, conversation_id, seq, role, sealed,"
            " characters) VALUES ($1, $2, 1, 'user', '\\x00'::bytea, 1)",
            tenant,
            conversation,
        )
        # An A2A push config of theirs, with a delivery in its log (#214).
        config = f"cfg-{uuid.uuid4().hex[:8]}"
        await conn.execute(
            "INSERT INTO a2a_push_configs (tenant_id, run_id, id, owner_id, agent_id, url,"
            " expires_at) VALUES ($1, 'exec_p', $2, $3, 'a', 'https://example.com/h',"
            " now() + interval '30 days')",
            tenant,
            config,
            principal,
        )
        await conn.execute(
            "INSERT INTO a2a_push_deliveries (tenant_id, id, run_id, config_id, event_id,"
            " event_type, payload) VALUES ($1, $2, 'exec_p', $3, 'e', 'run.finished', '{}')",
            tenant,
            f"a2p_{config}",
            config,
        )
        # A file they uploaded (ADR 0019).
        await conn.execute(
            "INSERT INTO files (tenant_id, id, name, media_type, size, sha256, origin, owner_id,"
            " state, expires_at) VALUES ($1, $3, 'invoice.pdf', 'application/pdf', 10,"
            " repeat('a', 64), 'upload', $2, 'clean', now() + interval '7 days')",
            tenant,
            principal,
            f"fil_{uuid.uuid4().hex}",
        )
        await conn.execute(
            "INSERT INTO connector_operations (operation_id, tenant_id, execution_id, instance,"
            " node_id, connector, action, idempotency_key, request_hash, status, principal_id)"
            " VALUES ($3, $1, 'e', 'i', 'n', 'gmail', 'send', 'k', 'h', 'confirmed', $2)",
            tenant,
            principal,
            f"op_{uuid.uuid4().hex}",
        )
        # A tenant-shared connection (personal ones are agent_connections' to delete).
        await conn.execute(
            "INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,"
            " created_by, status) VALUES ($1, 'weather', 'api_key', 'Weather', $2, 'active')",
            tenant,
            created_by,
        )
        memory = await conn.fetchval(
            "INSERT INTO memories (tenant_id, principal_id, agent_id, category, content, source,"
            " expires_at) VALUES ($1, $2, 'a', 'preferences', 'likes tea', 'agent',"
            " now() + interval '1 day') RETURNING id",
            tenant,
            principal,
        )
        await conn.execute(  # its vector (#220)
            "INSERT INTO memory_embeddings (tenant_id, memory_id, model, dimensions,"
            " content_sha256, embedding) VALUES ($1, $2, 'm', 3, $3, '[1,0,0]')",
            tenant,
            memory,
            "0" * 64,
        )
        source = await conn.fetchval(
            "INSERT INTO knowledge_sources (tenant_id, name, created_by, allowed_principals,"
            " active_version) VALUES ($1, 'Doc', $2, $3, 1) RETURNING id",
            tenant,
            created_by,
            list(source_readers),
        )
        await conn.execute(
            "INSERT INTO knowledge_versions (tenant_id, source_id, version, object_key, sha256,"
            " size_bytes, pipeline_version, status) VALUES ($1, $2, 1, 'k', $3, 1, 'p', 'ready')",
            tenant,
            source,
            "0" * 64,
        )
        await conn.execute(
            "INSERT INTO knowledge_chunks (tenant_id, source_id, version, chunk_index, text,"
            " token_count) VALUES ($1, $2, 1, 0, 'secret', 1)",
            tenant,
            source,
        )
        generation = await conn.fetchval(
            "INSERT INTO index_generations (tenant_id, model, dimensions, chunker_version)"
            " VALUES ($1, 'm', 768, 'c') RETURNING id",
            tenant,
        )
        await conn.execute(
            "INSERT INTO knowledge_embeddings (tenant_id, generation_id, source_id, version,"
            " chunk_index, dimensions, embedding) VALUES ($1, $2, $3, 1, 0, 768, $4::vector)",
            tenant,
            generation,
            source,
            VECTOR,
        )
        # The usage ledger (#126): an account, a settled hold, its event and its charge.
        # One account per tenant, so only the tenant's first populate adds them.
        if await conn.fetchval("SELECT count(*) FROM credit_accounts"):
            return str(source)
        account = await conn.fetchval(
            "INSERT INTO credit_accounts (tenant_id, balance) VALUES ($1, 900000) RETURNING id",
            tenant,
        )
        hold = await conn.fetchval(
            "INSERT INTO reservations (tenant_id, account_id, operation_id, amount, kind,"
            " status, closed_at) VALUES ($1, $2, 'op', 100000, 'model', 'settled', now())"
            " RETURNING id",
            tenant,
            account,
        )
        await conn.execute(
            "INSERT INTO usage_events (tenant_id, key, reservation_id, cost)"
            " VALUES ($1, 'ev', $2, 100000)",
            tenant,
            hold,
        )
        await conn.execute(
            "INSERT INTO ledger_entries (tenant_id, account_id, kind, amount, reservation_id,"
            " usage_event_key) VALUES ($1, $2, 'usage', -100000, $3, 'ev')",
            tenant,
            account,
            hold,
        )
        await conn.execute(
            "INSERT INTO credit_budgets (tenant_id, daily_limit) VALUES ($1, 5000000)", tenant
        )
        # A published agent and its binding (#138).
        await conn.execute(
            "INSERT INTO agents (tenant_id, agent_id, version, spec, spec_digest, published_by)"
            " VALUES ($1, 'agent-a', '1.0.0', '{}', $2, $3)",
            tenant,
            "sha256:" + "0" * 64,
            created_by,
        )
        await conn.execute(
            "INSERT INTO agent_bindings (tenant_id, agent_id, connector, connection_id, set_by)"
            " SELECT $1, 'agent-a', 'weather', id, $2 FROM connections WHERE tenant_id = $1",
            tenant,
            created_by,
        )
        # A release pinning the published agent (#37).
        await conn.execute(
            "INSERT INTO agent_releases (tenant_id, agent_id, stable_version, updated_by)"
            " VALUES ($1, 'agent-a', '1.0.0', $2)",
            tenant,
            created_by,
        )
        # A webhook and one of its deliveries (#142).
        hook = await conn.fetchval(
            "INSERT INTO webhooks (tenant_id, url, events, created_by)"
            " VALUES ($1, 'https://hooks.example.com/in', ARRAY['run.finished'], $2)"
            " RETURNING id",
            tenant,
            created_by,
        )
        await conn.execute(
            "INSERT INTO webhook_deliveries (tenant_id, id, webhook_id, event_id, event_type,"
            " execution_id, payload) VALUES ($1, 'whd_1', $2, 'e1', 'run.finished', 'exec_1',"
            " '{}')",
            tenant,
            hook,
        )
        await conn.execute(  # a builder session (#162)
            "INSERT INTO builder_sessions (tenant_id, id, principal_id) VALUES ($1, 'bld_1', 'u')",
            tenant,
        )
        # Its limits (set by an operator: the app may only read them), and a caller's
        # bucket (#140).
        schema = await conn.fetchval("SELECT current_schema()")
        operator = await connect(DATABASE_URL)
        try:
            await operator.execute(f'SET search_path TO "{schema}"')
            await operator.execute(
                "INSERT INTO tenant_limits (tenant_id, max_active_runs) VALUES ($1, 5)",
                uuid.UUID(str(tenant)),
            )
        finally:
            await operator.close()
        await conn.execute(
            "INSERT INTO caller_buckets (tenant_id, caller, tokens) VALUES ($1, 'key:1', 3)",
            tenant,
        )
        # A run in the runs index (#139).
        await conn.execute(
            "INSERT INTO runs (tenant_id, execution_id, agent_id, agent_version, principal_id,"
            " principal_kind, deadline_at) VALUES ($1, 'exec_1', 'agent-a', '1.0.0', $2,"
            " 'user', now())",
            tenant,
            principal,
        )
        # The gateway's identity data (#137): a mapping, a key, an audit event.
        await conn.execute(
            "INSERT INTO tenant_identities (tenant_id, issuer, organization)"
            " VALUES ($1, 'https://id.example', $2)",
            tenant,
            f"org-{tenant}",
        )
        await conn.execute(
            "INSERT INTO api_keys (tenant_id, prefix, secret_sha256, name, grants, created_by)"
            " VALUES ($1, $2, $3, 'k', '{}', $4)",
            tenant,
            uuid.uuid4().hex[:12],
            "0" * 64,
            created_by,
        )
        await conn.execute(
            "INSERT INTO audit_events (tenant_id, principal_id, principal_kind, credential,"
            " method, path, status, request_id)"
            " VALUES ($1, $2, 'user', 'oidc', 'GET', '/', 200, 'r')",
            tenant,
            principal,
        )
    return str(source)


async def counts(db, tenant, *, deleting=False):
    async with db.tenant(tenant, deleting=deleting) as conn:
        return {
            t: await conn.fetchval(f'SELECT count(*) FROM "{t}"')  # noqa: S608
            for t in await tenant_tables(conn)
        }


# --- tenants ---------------------------------------------------------------------------------


async def test_tenant_tables_are_found_and_ordered_children_first(db):
    tenant = await db.create_tenant("Acme")
    async with db.tenant(tenant) as conn:
        tables = await tenant_tables(conn)
    assert set(tables) >= {
        "principals",
        "connector_operations",
        "connections",
        "memories",
        "knowledge_sources",
        "knowledge_versions",
        "knowledge_chunks",
        "index_generations",
        "knowledge_embeddings",
        "memory_embeddings",
    }
    pos = {t: i for i, t in enumerate(tables)}
    assert pos["memory_embeddings"] < pos["memories"]
    assert pos["knowledge_embeddings"] < pos["knowledge_chunks"] < pos["knowledge_versions"]
    assert pos["knowledge_versions"] < pos["knowledge_sources"]
    assert pos["knowledge_embeddings"] < pos["index_generations"]


async def test_deleting_a_tenant_leaves_nothing_and_touches_no_one_else(db):
    acme, globex = await db.create_tenant("Acme"), await db.create_tenant("Globex")
    await populate(db, acme)
    await populate(db, globex)
    before = await counts(db, globex)
    deletion = Deletion(db, batch_size=1)  # tiny batches: the loops must run to the end

    await deletion.begin_tenant(acme)
    removed = await deletion.delete_tenant_rows(acme)
    assert all(removed[t] == 1 for t in removed), removed
    assert await deletion.remaining_rows(acme) == {}
    await deletion.finish_tenant(acme)

    assert set((await counts(db, acme, deleting=True)).values()) == {0}
    assert await counts(db, globex) == before
    async with db.tenant(acme, deleting=True) as conn:
        tomb = await conn.fetchrow("SELECT name, status, deleted_at FROM tenants")
    assert (tomb["name"], tomb["status"]) == ("[deleted]", "deleted") and tomb["deleted_at"]
    assert acme not in await deletion.tenants()


async def test_no_tenant_work_starts_once_deletion_begins(db):
    acme = await db.create_tenant("Acme")
    await Deletion(db).begin_tenant(acme)
    with pytest.raises(TenantUnavailable, match="deleting"):
        async with db.tenant(acme):
            pass
    async with db.tenant(acme, deleting=True):  # only the deletion itself
        pass


async def test_a_deletion_can_only_finish_when_nothing_is_left(db):
    acme = await db.create_tenant("Acme")
    await populate(db, acme)
    deletion = Deletion(db)
    await deletion.begin_tenant(acme)
    with pytest.raises(RuntimeError, match="still has rows"):
        await deletion.finish_tenant(acme)


async def test_deletion_steps_can_run_again(db):
    acme = await db.create_tenant("Acme")
    await populate(db, acme)
    deletion = Deletion(db)
    for _ in range(2):
        await deletion.begin_tenant(acme)
        await deletion.delete_tenant_rows(acme)
    await deletion.finish_tenant(acme)
    await deletion.finish_tenant(acme)
    await deletion.begin_tenant(acme)  # a deletion started again after it finished


async def test_unknown_tenants_are_unavailable(db):
    with pytest.raises(TenantUnavailable, match="no tenant"):
        async with db.tenant(str(uuid.uuid4())):
            pass


# --- users -------------------------------------------------------------------------------------


async def test_forgetting_a_user_removes_their_data_and_keeps_everyone_elses(db):
    acme = await db.create_tenant("Acme")
    private = await populate(db, acme, "alice", source_readers=["alice"], created_by="alice")
    shared = await populate(db, acme, "bob", source_readers=["alice", "bob"], created_by="admin")
    deletion = Deletion(db)
    assert await deletion.triggers(acme, "alice") == [("triage", "t_alice")]

    assert await deletion.private_sources(acme, "alice") == [private]
    await deletion.delete_source_rows(acme, private)
    summary = await deletion.forget_principal_rows(acme, "alice")
    assert summary == {
        "memories": 1,
        "access_lists": 1,
        "operations": 1,
        "principals": 1,
        "builder_sessions": 0,
        "triggers": 1,  # theirs; bob's stays
    }
    assert await deletion.triggers(acme) == [("triage", "t_bob")]

    async with db.tenant(acme) as conn:
        assert (
            await conn.fetchval("SELECT count(*) FROM knowledge_sources WHERE id = $1", private)
            == 0
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM knowledge_chunks WHERE source_id = $1", private
            )
            == 0
        )
        assert await conn.fetchval(
            "SELECT allowed_principals FROM knowledge_sources WHERE id = $1", shared
        ) == ["bob"]
        assert (
            await conn.fetchval("SELECT count(*) FROM memories WHERE principal_id = 'alice'") == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM memories WHERE principal_id = 'bob'") == 1
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM connector_operations WHERE principal_id = 'alice'"
            )
            == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM connector_operations") == 2  # kept
        assert await conn.fetchval("SELECT count(*) FROM principals") == 1


async def test_a_document_shared_with_one_user_by_someone_else_isnt_theirs_to_lose(db):
    acme = await db.create_tenant("Acme")
    await populate(db, acme, "alice", source_readers=["alice"], created_by="admin")
    assert await Deletion(db).private_sources(acme, "alice") == []


async def test_nobody_is_everyone(db):
    acme = await db.create_tenant("Acme")
    with pytest.raises(ValueError):
        await Deletion(db).forget_principal_rows(acme, "*")


# --- retention ----------------------------------------------------------------------------------


async def age(db, tenant, table, days, where="true"):
    async with db.tenant(tenant) as conn:
        await conn.execute(
            f"UPDATE {table} SET updated_at = now() - make_interval(days => $1) WHERE {where}",  # noqa: S608
            days,
        )


async def test_superseded_and_failed_versions_expire_but_the_active_one_never(db):
    acme = await db.create_tenant("Acme")
    source = await populate(db, acme)
    async with db.tenant(acme) as conn:
        for version, status, quarantined in [
            (2, "ready", False),
            (3, "failed", False),
            (4, "failed", True),
        ]:
            await conn.execute(
                "INSERT INTO knowledge_versions (tenant_id, source_id, version, object_key, sha256,"
                " size_bytes, pipeline_version, status, quarantined)"
                " VALUES (app_tenant(), $1, $2, 'k', $3, 1, 'p', $4, $5)",
                source,
                version,
                "0" * 64,
                status,
                quarantined,
            )
        await conn.execute("UPDATE knowledge_sources SET active_version = 2")
    deletion, policy = Deletion(db), RetentionPolicy()
    await age(db, acme, "knowledge_versions", 40)
    expired = await deletion.expired_versions(acme, policy)
    assert expired == [(source, 1), (source, 3)]  # not 2 (active), not 4 (quarantine: 90 days)
    await age(db, acme, "knowledge_versions", 100)
    assert (source, 4) in await deletion.expired_versions(acme, policy)
    for _, version in expired:
        await deletion.delete_version_rows(acme, source, version)
    async with db.tenant(acme) as conn:
        left = [
            r["version"]
            for r in await conn.fetch("SELECT version FROM knowledge_versions ORDER BY 1")
        ]
        assert left == [2, 4]
        assert await conn.fetchval("SELECT count(*) FROM knowledge_chunks") == 0  # v1's


async def test_only_settled_write_records_expire(db):
    acme = await db.create_tenant("Acme")
    await populate(db, acme)
    async with db.tenant(acme) as conn:
        await conn.execute(
            "INSERT INTO connector_operations (operation_id, tenant_id, execution_id, instance,"
            " node_id, connector, action, idempotency_key, request_hash, status)"
            " VALUES ('op_unsure', app_tenant(), 'e', 'i', 'n', 'g', 's', 'k', 'h', 'uncertain')"
        )
    await age(db, acme, "connector_operations", 100)
    assert await Deletion(db).expire_operations(acme, RetentionPolicy()) == 1
    async with db.tenant(acme) as conn:
        assert await conn.fetchval("SELECT operation_id FROM connector_operations") == "op_unsure"


async def test_memory_expiry_skips_tenants_being_deleted(db):
    acme, globex = await db.create_tenant("Acme"), await db.create_tenant("Globex")
    await populate(db, acme)
    await populate(db, globex)
    for tenant in (acme, globex):
        async with db.tenant(tenant) as conn:
            await conn.execute("UPDATE memories SET expires_at = now() - interval '1 day'")
    await Deletion(db).begin_tenant(acme)
    assert await MemoryStore(db).expire() == 1  # globex's; acme is left to its deletion


async def trigger(conn, tenant, owner, name="nightly"):
    """A trigger owned by `owner`, and one firing of it (ADR 0018)."""
    await conn.execute(
        "INSERT INTO triggers (tenant_id, agent_id, name, kind, version, config, owner_id,"
        " owner_roles, authorized_until) VALUES ($1, 'triage', $2, 'schedule', '1.0.0',"
        " '{}'::jsonb, $3, '{operator}', now() + interval '30 days')",
        tenant, name, owner,
    )  # fmt: skip
    await conn.execute(
        "INSERT INTO trigger_firings (tenant_id, agent_id, name, firing_key, outcome)"
        " VALUES ($1, 'triage', $2, 'trigger:triage/x:2026', 'succeeded')",
        tenant, name,
    )  # fmt: skip
