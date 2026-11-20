"""Tenant isolation in the database (ADR 0007, #75, acceptance #21).

Everything here runs through the platform roles with row-level security in
force, using hand-written SQL: these tests prove the database stops a
cross-tenant read or write even when application code forgets to filter.
"""

import os
import uuid

import asyncpg
import pytest
import pytest_asyncio

from platform_db import Database, TenantRequired, connect, migrate, tenant_uuid

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)

# Tables that are deliberately not tenant-owned (ADR 0007 §3). Adding one is a
# reviewed decision: a forgotten policy must not hide among them.
# Platform-wide, with no tenant data: migrations, and model providers' limits (#129).
GLOBAL_TABLES = {"schema_migrations", "provider_limits", "provider_buckets", "provider_leases"}


@pytest_asyncio.fixture
async def schema():
    name = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=name)
    yield name
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{name}" CASCADE')
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def app(schema):
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    yield db
    await db.close()


@pytest_asyncio.fixture
async def tenants(app):
    """Two tenants, each with one row in every tenant-owned table."""
    a, b = await app.create_tenant("Acme"), await app.create_tenant("Globex")
    for tenant in (a, b):
        async with app.tenant(tenant) as conn:
            await conn.execute(
                "INSERT INTO principals (tenant_id, kind, external_id) VALUES ($1, 'user', $2)",
                tenant,
                f"user-of-{tenant}",
            )
            await conn.execute(
                "INSERT INTO connector_operations (operation_id, tenant_id, execution_id,"
                " instance, node_id, connector, action, idempotency_key, request_hash, status)"
                " VALUES ('op_shared', $1, 'e', 'i', 'n', 'gmail', 'send', 'k', 'h', 'prepared')",
                tenant,
            )
            await conn.execute(
                "INSERT INTO memories (tenant_id, principal_id, agent_id, category, content,"
                " source, expires_at) VALUES ($1, 'u', 'a', 'preferences', 'likes tea', 'agent',"
                " now() + interval '1 day')",
                tenant,
            )
            source = await conn.fetchval(
                "INSERT INTO knowledge_sources (tenant_id, name, created_by)"
                " VALUES ($1, 'Handbook', 'u') RETURNING id",
                tenant,
            )
            await conn.execute(
                "INSERT INTO knowledge_versions (tenant_id, source_id, version, object_key,"
                " sha256, size_bytes, pipeline_version) VALUES ($1, $2, 1, 'k', $3, 1, 'p')",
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
                "[" + ",".join(["0.1"] * 768) + "]",
            )
    return a, b


TENANT_TABLES = [
    "principals",
    "connector_operations",
    "memories",
    "knowledge_sources",
    "knowledge_versions",
    "knowledge_chunks",
    "index_generations",
    "knowledge_embeddings",
]


# --- reads ---------------------------------------------------------------------------


@pytest.mark.parametrize("table", TENANT_TABLES)
async def test_a_tenant_sees_only_its_own_rows(app, tenants, table):
    a, b = tenants
    async with app.tenant(a) as conn:
        owners = await conn.fetch(f"SELECT tenant_id FROM {table}")  # noqa: S608 - no WHERE
        named = await conn.fetchval(
            f"SELECT count(*) FROM {table} WHERE tenant_id = $1",  # noqa: S608
            b,
        )
    assert {str(r["tenant_id"]) for r in owners} == {a}
    assert named == 0  # asking for B's rows by ID returns nothing


async def test_a_tenant_sees_only_its_own_tenant_row(app, tenants):
    a, _ = tenants
    async with app.tenant(a) as conn:
        rows = await conn.fetch("SELECT id, name FROM tenants")
    assert [(str(r["id"]), r["name"]) for r in rows] == [(a, "Acme")]


async def test_the_same_operation_id_in_two_tenants_is_two_operations(app, tenants):
    a, b = tenants
    for tenant in (a, b):
        async with app.tenant(tenant) as conn:
            rows = await conn.fetch(
                "SELECT tenant_id FROM connector_operations WHERE operation_id = 'op_shared'"
            )
        assert [str(r["tenant_id"]) for r in rows] == [tenant]


# --- writes --------------------------------------------------------------------------


async def test_inserting_into_another_tenant_is_refused(app, tenants):
    a, b = tenants
    async with app.tenant(a) as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
            await conn.execute(
                "INSERT INTO principals (tenant_id, kind, external_id) VALUES ($1, 'user', 'x')",
                b,
            )


@pytest.mark.parametrize("table", TENANT_TABLES)
async def test_another_tenants_rows_cant_be_updated_or_deleted(app, tenants, table):
    a, b = tenants
    async with app.tenant(a) as conn:
        updated = await conn.execute(
            f"UPDATE {table} SET tenant_id = tenant_id WHERE tenant_id = $1",  # noqa: S608
            b,
        )
        deleted = await conn.execute(
            f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
            b,
        )
    assert (updated, deleted) == ("UPDATE 0", "DELETE 0")
    async with app.tenant(b) as conn:
        assert await conn.fetchval(f"SELECT count(*) FROM {table}") == 1  # noqa: S608


async def test_a_row_cant_be_moved_to_another_tenant(app, tenants):
    a, b = tenants
    async with app.tenant(a) as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
            await conn.execute("UPDATE principals SET tenant_id = $1", b)


async def test_another_tenant_cant_be_renamed(app, tenants):
    a, b = tenants
    async with app.tenant(a) as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):  # app may only read tenants
            await conn.execute("UPDATE tenants SET name = 'pwned' WHERE id = $1", b)


# --- no tenant, or a bad one ----------------------------------------------------------


@pytest.mark.parametrize("setting", [None, ""])
async def test_without_a_tenant_nothing_is_visible_or_writable(app, tenants, setting):
    _, b = tenants
    async with app.pool.acquire() as conn, conn.transaction():
        if setting is not None:
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", setting)
        for table in [*TENANT_TABLES, "tenants"]:
            assert await conn.fetchval(f"SELECT count(*) FROM {table}") == 0  # noqa: S608
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
            await conn.execute(
                "INSERT INTO principals (tenant_id, kind, external_id) VALUES ($1, 'user', 'x')",
                b,
            )


async def test_the_tenant_setting_ends_with_the_transaction(app, tenants):
    a, _ = tenants
    async with app.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", a)
            assert await conn.fetchval("SELECT count(*) FROM principals") == 1
        # same connection, next transaction: the tenant is gone
        assert await conn.fetchval("SELECT count(*) FROM principals") == 0


@pytest.mark.parametrize("bad", [None, "", "not-a-uuid", "1; DROP TABLE tenants"])
async def test_tenant_work_needs_a_valid_tenant_id(app, bad):
    with pytest.raises(TenantRequired):
        async with app.tenant(bad):
            pass


def test_tenant_ids_are_canonicalised():
    tid = uuid.uuid4()
    assert tenant_uuid(str(tid).upper()) == str(tid)
    assert tenant_uuid(tid) == str(tid)


async def test_tenant_ids_are_uuidv7(app):
    assert uuid.UUID(await app.create_tenant("Initech")).version == 7


# --- the roles ------------------------------------------------------------------------


async def test_the_owner_is_bound_by_row_level_security_too(schema, tenants):
    owner = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_owner")
    try:
        async with owner.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM principals") == 0
    finally:
        await owner.close()


async def test_readonly_can_read_its_tenant_but_not_write(schema, tenants):
    a, _ = tenants
    ro = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_readonly")
    try:
        async with ro.tenant(a) as conn:
            assert await conn.fetchval("SELECT count(*) FROM principals") == 1
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("DELETE FROM principals")
    finally:
        await ro.close()


@pytest.mark.parametrize(
    "statement",
    [
        "TRUNCATE principals",
        "ALTER TABLE principals DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE principals NO FORCE ROW LEVEL SECURITY",
        "DROP POLICY tenant_isolation ON principals",
        "CREATE TABLE sneaky (id int)",
        "SELECT * FROM schema_migrations",
    ],
)
async def test_the_app_role_cant_change_the_rules(app, tenants, statement):
    a, _ = tenants
    async with app.tenant(a) as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute(statement)


async def test_no_platform_role_bypasses_row_level_security():
    conn = await connect(DATABASE_URL)
    try:
        rows = await conn.fetch(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles"
            " WHERE rolname LIKE 'agent_builder_%'"
        )
    finally:
        await conn.close()
    assert {r["rolname"] for r in rows} >= {
        "agent_builder_owner",
        "agent_builder_app",
        "agent_builder_readonly",
    }
    assert not any(r["rolsuper"] or r["rolbypassrls"] for r in rows)


# --- every table is covered (ADR 0007 §4) -----------------------------------------------


async def test_every_table_is_tenant_owned_with_forced_rls_or_explicitly_global(schema):
    conn = await connect(DATABASE_URL, schema=schema)
    try:
        tables = await conn.fetch(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid
                           AND a.attname = 'tenant_id' AND NOT a.attisdropped) AS has_tenant,
                   EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid
                           AND p.polname = 'tenant_isolation') AS has_policy,
                   r.rolname AS owner
            FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner
            WHERE c.relnamespace = $1::regnamespace AND c.relkind IN ('r', 'p')
            """,
            schema,
        )
    finally:
        await conn.close()
    problems = []
    for t in tables:
        name = t["relname"]
        if name in GLOBAL_TABLES:
            continue
        if not (t["has_tenant"] or name == "tenants"):
            problems.append(f"{name}: no tenant_id, and not in GLOBAL_TABLES")
        if not (t["relrowsecurity"] and t["relforcerowsecurity"]):
            problems.append(f"{name}: row-level security is not enabled and forced")
        if not t["has_policy"]:
            problems.append(f"{name}: no tenant_isolation policy")
        if t["owner"] != "agent_builder_owner":
            problems.append(f"{name}: owned by {t['owner']}, not agent_builder_owner")
    assert not problems, "\n".join(problems)
    assert {"tenants", "principals", "connector_operations", "memories"} <= {
        t["relname"] for t in tables
    }
