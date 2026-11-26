"""Deleting tenants and users across every store, end to end on Temporal (#82).

The tenant's data lives in three places: PostgreSQL rows, object-storage files,
and Temporal run histories. A deletion must empty all three for that tenant,
and touch nothing of any other.
"""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from temporalio.common import SearchAttributeKey
from temporalio.testing import WorkflowEnvironment

from agent_connections import ConnectionService, InMemorySecretStore
from agent_spec.catalog import Catalog, CatalogEntry
from agent_worker.deletion import (
    DeletionActivities,
    RetentionInput,
    RetentionWorkflow,
    build_deletion_worker,
    delete_tenant,
    forget_principal,
    tenant_prefix,
)
from agent_worker.knowledge.activities import Ingestion, KnowledgeActivities, build_knowledge_worker
from agent_worker.knowledge.parser import FakeParser
from agent_worker.knowledge.scanner import FakeScanner
from agent_worker.payloads import InMemoryObjectStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")
DOC = b"# Policy\nRefunds within 30 days.\n"
WEATHER = CatalogEntry.model_validate(
    {
        "connector_id": "weather",
        "version": "1.0.0",
        "kind": "fake",
        "title": "Weather",
        "auth": "api_key",
        "actions": {"forecast.get": {"description": "Forecast.", "writes": False}},
    }
)


@pytest_asyncio.fixture(scope="module")
async def env():
    """Temporal's dev server, not the time-skipping one: deletion lists a tenant's runs
    by search attribute, which needs real visibility."""
    async with await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    ) as environment:
        yield environment


@asynccontextmanager
async def stack(env):
    from platform_db import Database, connect, migrate
    from platform_db.deletion import Deletion
    from platform_db.knowledge import KnowledgeStore
    from platform_db.memory import MemoryStore

    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    knowledge, memory, objects = KnowledgeStore(db), MemoryStore(db), InMemoryObjectStore()
    connections = ConnectionService(db, InMemorySecretStore(), Catalog([WEATHER]))
    webhook_secrets = InMemorySecretStore()
    queue = f"dq-{uuid.uuid4().hex[:8]}"  # deletion
    kqueue = f"kq-{uuid.uuid4().hex[:8]}"  # ingestion
    ingest_acts = KnowledgeActivities(
        store=knowledge, objects=objects, scanner=FakeScanner(), parser=FakeParser()
    )
    delete_acts = DeletionActivities(
        deletion=Deletion(db, batch_size=2),
        objects=objects,
        memory=memory,
        client=env.client,
        connections=connections,
        webhook_secrets=webhook_secrets,
    )
    try:
        async with (
            build_knowledge_worker(
                env.client, ingest_acts, task_queue=kqueue, max_cached_workflows=0
            ),
            build_deletion_worker(
                env.client, delete_acts, task_queue=queue, max_cached_workflows=0
            ),
        ):
            yield {
                "db": db,
                "knowledge": knowledge,
                "memory": memory,
                "objects": objects,
                "connections": connections,
                "webhook_secrets": webhook_secrets,
                "ingestion": Ingestion(env.client, knowledge, objects, task_queue=kqueue),
                "queue": queue,
            }
    finally:
        await db.close()
        conn = await connect(DATABASE_URL)
        try:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            await conn.close()


async def tenant_with_data(env, s, name, *, uploader="admin", readers=("*",)):
    tenant = await s["db"].create_tenant(name)
    src = await s["knowledge"].create_source(
        tenant, name="Doc", created_by=uploader, allowed_principals=list(readers)
    )
    v = await s["ingestion"].upload(tenant, src.id, DOC + name.encode())
    assert await env.client.get_workflow_handle(s["ingestion"].workflow_id(v)).result() == "ready"
    await s["memory"].write(
        tenant,
        principal_id="alice",
        agent_id="a",
        category="prefs",
        content="likes tea",
        allowed_categories=["prefs"],
        retention_days=30,
    )
    await s["connections"].create_with_secret(
        tenant,
        "alice",
        connector_id="weather",
        display_name="Alice's weather",
        credential={"api_key": f"key-{name}"},
    )
    await s["webhook_secrets"].write(f"{tenant}/{uuid.uuid4()}", {"secret": f"whsec-{name}"})
    return tenant, src


async def runs_of(env, tenant, *, expect=None):
    """The tenant's runs. Visibility is eventually consistent, so wait for `expect`."""
    for _ in range(50):
        runs = [w async for w in env.client.list_workflows(f"AgentTenantId = '{tenant}'")]
        if expect is None or expect(runs):
            return runs
        await asyncio.sleep(0.2)
    return runs


async def test_deleting_a_tenant_empties_every_store_and_spares_the_others(env):
    async with stack(env) as s:
        acme, _ = await tenant_with_data(env, s, "Acme")
        globex, _ = await tenant_with_data(env, s, "Globex")
        assert s["objects"].list_prefix(tenant_prefix(acme))
        assert await runs_of(env, acme, expect=bool)

        handle = await delete_tenant(env.client, acme, task_queue=s["queue"])
        summary = await handle.result()
        assert summary["objects"] == 1 and summary["temporal_runs"] >= 1
        assert summary["connection_secrets"] == 1
        assert await s["connections"].remaining_secrets(acme) == []
        assert len(await s["connections"].remaining_secrets(globex)) == 1
        assert summary["webhook_secrets"] == 1  # webhook signing secrets go too (#142)
        assert summary["schedules"] == 0  # the step ran (triggers' schedules: ADR 0018)
        assert await s["webhook_secrets"].list(acme) == []
        assert len(await s["webhook_secrets"].list(globex)) == 1

        from platform_db.deletion import Deletion

        assert await Deletion(s["db"]).remaining_rows(acme) == {}
        assert s["objects"].list_prefix(tenant_prefix(acme)) == []
        assert await runs_of(env, acme, expect=lambda r: not r) == []
        # Globex is untouched in all three.
        assert await Deletion(s["db"]).remaining_rows(globex) != {}
        assert len(s["objects"].list_prefix(tenant_prefix(globex))) == 1
        assert await runs_of(env, globex, expect=bool)

        again = await delete_tenant(env.client, acme, task_queue=s["queue"])
        assert (await again.result()) == summary  # joining the finished deletion


async def test_forgetting_a_user_removes_their_private_documents_and_memories(env):
    async with stack(env) as s:
        acme, shared = await tenant_with_data(env, s, "Acme", readers=["alice", "bob"])
        private = await s["knowledge"].create_source(
            acme, name="Alice's notes", created_by="alice", allowed_principals=["alice"]
        )
        v = await s["ingestion"].upload(acme, private.id, b"# Notes\nMy private notes.\n")
        await env.client.get_workflow_handle(s["ingestion"].workflow_id(v)).result()

        _, hers = await a_file(s, acme, owner="alice")
        _, his = await a_file(s, acme, owner="bob")
        await a_conversation(s, acme, owner="alice")
        await a_conversation(s, acme, owner="bob")
        await a_push_config(s, acme, owner="alice")
        await a_push_config(s, acme, owner="bob")

        handle = await forget_principal(env.client, acme, "alice", task_queue=s["queue"])
        summary = await handle.result()
        assert summary["uploads"] == 1  # hers, not his
        assert summary["conversations"] == 1 and await conversations_left(s, acme) == (1, 1)
        assert summary["push_configs"] == 1 and await push_configs_left(s, acme) == (1, 1)
        async with s["db"].tenant(acme) as conn:  # bob's is the one left
            assert await conn.fetchval("SELECT owner_id FROM a2a_push_configs") == "bob"
        assert s["objects"].list_prefix(hers) == [] and s["objects"].list_prefix(his) != []
        assert summary["private_documents"] == 1 and summary["files"] == 1
        assert summary["memories"] == 1 and summary["access_lists"] == 1
        assert summary["connections.deleted"] == 1
        assert await s["connections"].remaining_secrets(acme) == []
        assert "alice" not in handle.id  # the workflow ID doesn't reveal who

        assert s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{private.id}/") == []
        assert len(s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{shared.id}/")) == 1
        assert (await s["knowledge"].get_source(acme, shared.id)).allowed_principals == ("bob",)
        assert await s["memory"].list_memories(acme, principal_id="alice") == []


async def test_deleting_one_source_removes_its_files_and_rows_only(env):
    """#219: an admin deletes a source. Retrieval stops at once; then it's all gone."""
    from agent_worker.deletion import delete_source
    from platform_db.knowledge import SourceNotFound
    from platform_db.retrieval import KnowledgeRetriever

    async with stack(env) as s:
        acme, kept = await tenant_with_data(env, s, "Acme")
        gone = await s["knowledge"].create_source(
            acme, name="Old policies", created_by="admin", allowed_principals=["*"]
        )
        for text in (b"# Old\nRefunds take 90 days.\n", b"# Old\nRefunds take 60 days.\n"):
            v = await s["ingestion"].upload(acme, gone.id, text)
            await env.client.get_workflow_handle(s["ingestion"].workflow_id(v)).result()
        search = KnowledgeRetriever(s["db"])
        found = await search.search(acme, principal_id="alice", query="Refunds")
        assert gone.id in {h.source_id for h in found.hits}

        await s["knowledge"].mark_deleting(acme, gone.id)  # what the gateway does first
        found = await search.search(acme, principal_id="alice", query="Refunds")
        assert gone.id not in {h.source_id for h in found.hits}  # unserved at once

        handle = await delete_source(env.client, acme, gone.id, task_queue=s["queue"])
        assert await handle.result() == {"files": 2}
        assert s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{gone.id}/") == []
        with pytest.raises(SourceNotFound):
            await s["knowledge"].get_source(acme, gone.id)
        async with s["db"].tenant(acme) as conn:
            for table in ("knowledge_versions", "knowledge_chunks", "knowledge_embeddings"):
                left = await conn.fetchval(
                    f"SELECT count(*) FROM {table} WHERE source_id = $1::uuid",  # noqa: S608
                    gone.id,
                )
                assert left == 0, table
        # The other source is untouched.
        assert len(s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{kept.id}/")) == 1
        assert (await s["knowledge"].get_source(acme, kept.id)).status == "active"
        again = await delete_source(env.client, acme, gone.id, task_queue=s["queue"])
        assert again.id == handle.id  # joined, never run twice


async def a_file(s, tenant, *, owner="alice", run_id=None, days=7):
    """A file with its bytes (ADR 0019): an upload, or a run's file."""
    from datetime import timedelta

    from agent_worker.files import FileVault, file_folder
    from platform_db.files import FileIndex, new_id

    file_id = new_id()
    await FileVault(s["objects"]).put(tenant, file_id, b"%PDF-1.7 ...")
    await FileIndex(s["db"]).add(
        tenant, file_id, name="a.pdf", media_type="application/pdf", size=12, sha256="a" * 64,
        origin="connector" if run_id else "upload", owner_id=None if run_id else owner,
        run_id=run_id,
    )  # fmt: skip
    async with s["db"].tenant(tenant) as conn:
        await conn.execute(
            "UPDATE files SET expires_at = now() + $2 WHERE id = $1", file_id, timedelta(days=days)
        )
    return file_id, file_folder(tenant, file_id)


async def a_conversation(s, tenant, *, owner="alice", days=30):
    """A conversation with one message (ADR 0020): sealed text, as the gateway writes it."""
    from datetime import timedelta

    from platform_db.conversations import ConversationStore

    store = ConversationStore(s["db"])
    made = await store.create(tenant, agent_id="support-chat", agent_version="1.0.0",
                              owner_id=owner, channel="api")  # fmt: skip
    await store.begin(tenant, made.id, seq=1, sealed=b"ABF1...", characters=5, run_id="exec_x")
    async with s["db"].tenant(tenant) as conn:
        await conn.execute("UPDATE conversations SET expires_at = now() + $2 WHERE id = $1",
                           made.id, timedelta(days=days))  # fmt: skip
    return made.id


async def a_push_config(s, tenant, *, owner="alice", days=30):
    """An A2A push config (#214), with one delivery in its log."""
    config = f"cfg-{uuid.uuid4().hex[:8]}"
    async with s["db"].tenant(tenant) as conn:
        await conn.execute(
            """INSERT INTO a2a_push_configs (tenant_id, run_id, id, owner_id, agent_id, url,
                   sealed, expires_at)
               VALUES (app_tenant(), 'exec_p', $1, $2, 'a', 'https://example.com/h',
                       '\\x00'::bytea, now() + make_interval(days => $3))""",
            config, owner, days,
        )  # fmt: skip
        await conn.execute(
            """INSERT INTO a2a_push_deliveries (tenant_id, id, run_id, config_id, event_id,
                   event_type, payload)
               VALUES (app_tenant(), $1, 'exec_p', $2, 'e', 'run.finished', '{}'::jsonb)""",
            f"a2p_{config}", config,
        )  # fmt: skip
    return config


async def push_configs_left(s, tenant):
    async with s["db"].tenant(tenant) as conn:
        return (await conn.fetchval("SELECT count(*) FROM a2a_push_configs"),
                await conn.fetchval("SELECT count(*) FROM a2a_push_deliveries"))  # fmt: skip


async def conversations_left(s, tenant):
    async with s["db"].tenant(tenant) as conn:
        return (await conn.fetchval("SELECT count(*) FROM conversations"),
                await conn.fetchval("SELECT count(*) FROM conversation_messages"))  # fmt: skip


async def test_retention_removes_expired_data_everywhere(env):
    async with stack(env) as s:
        acme, src = await tenant_with_data(env, s, "Acme")
        newer = await s["ingestion"].upload(acme, src.id, b"# Policy\nRefunds within 60 days.\n")
        await env.client.get_workflow_handle(s["ingestion"].workflow_id(newer)).result()
        async with s["db"].tenant(acme) as conn:
            await conn.execute(
                "UPDATE knowledge_versions SET updated_at = now() - interval '40 days'"
                " WHERE version = 1"
            )
            await conn.execute("UPDATE memories SET expires_at = now() - interval '1 day'")
        _, old = await a_file(s, acme, run_id="exec_old", days=-1)  # past its time
        _, kept = await a_file(s, acme)
        await a_conversation(s, acme, days=-1)  # past the tenant's retention
        await a_conversation(s, acme, owner="bob")
        await a_push_config(s, acme, days=-1)  # past its 30 days (#214)
        await a_push_config(s, acme, owner="bob")
        result = await env.client.execute_workflow(
            RetentionWorkflow.run,
            RetentionInput(),
            id=f"retention-{uuid.uuid4().hex[:6]}",
            task_queue=s["queue"],
        )
        assert result == {"memories": 1, "versions": 1, "files": 1, "operations": 0, "payloads": 0,
                          "run_files": 1, "conversations": 1, "push_configs": 1,
                          "undecryptable_runs": 0}  # fmt: skip
        assert s["objects"].list_prefix(old) == [] and s["objects"].list_prefix(kept) != []
        assert await conversations_left(s, acme) == (1, 1)  # bob's, still current
        assert await push_configs_left(s, acme) == (1, 1)  # bob's, with its delivery
        assert s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{src.id}/v1/") == []
        assert len(s["objects"].list_prefix(f"{tenant_prefix(acme)}knowledge/{src.id}/v2/")) == 1


def test_deleting_by_prefix_refuses_broad_prefixes():
    store = InMemoryObjectStore()
    for prefix in ("", "tenants/", "tenants", "tenants/x"):
        with pytest.raises(ValueError):
            store.delete_prefix(prefix)


async def test_a_tenants_trigger_schedules_are_deleted_with_it():
    """ADR 0018: a deleted tenant's agents mustn't keep firing."""
    from agent_worker.deletion import DeletionActivities, TenantDeletionInput
    from agent_worker.ids import trigger_schedule_id

    tenant = str(uuid.uuid4())
    deleted = []

    class Handle:
        def __init__(self, sid):
            self.sid = sid

        async def delete(self):
            deleted.append(self.sid)

    class Client:
        def get_schedule_handle(self, sid):
            return Handle(sid)

    class Deletion:
        async def triggers(self, tenant_id, principal_id=None, *, deleting=False):
            assert deleting  # it's being deleted: only deletion may read it now
            return [("digest", "nightly"), ("triage", "inbox")]

    acts = DeletionActivities(deletion=Deletion(), objects=None, client=Client())
    assert await acts.tenant_schedules(TenantDeletionInput(tenant)) == 2
    assert deleted == [trigger_schedule_id(tenant, "digest", "nightly"),
                       trigger_schedule_id(tenant, "triage", "inbox")]  # fmt: skip
