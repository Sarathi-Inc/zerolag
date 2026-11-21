"""The backup and restore drill (acceptance #39), against the running local stack.

Backed up, a tenant deleted, the backup restored (the tenant comes back), deletions
reapplied (it's gone again), and everything else exactly as it was backed up. Opt-in:
set AGENT_BUILDER_BACKUP_TESTS=1 with `docker compose up` running. It works in databases
and objects of its own, and removes them at the end.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENT_BUILDER_BACKUP_TESTS") != "1",
    reason="set AGENT_BUILDER_BACKUP_TESTS=1, with the local stack running",
)
HOST_DSN = "postgresql://platform:platform-local-only@127.0.0.1:5432/{}"


@pytest_asyncio.fixture(scope="module")
async def env():
    """Temporal's dev server, for the deletion workflow: it lists a tenant's runs by
    search attribute, which the time-skipping test server can't do."""
    from temporalio.common import SearchAttributeKey
    from temporalio.testing import WorkflowEnvironment

    async with await WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("AgentTenantId")]
    ) as environment:
        yield environment


@pytest_asyncio.fixture
async def drill(tmp_path):
    import backup as tool

    from platform_db import migrate

    tag = uuid.uuid4().hex[:8]
    names = {"src": f"drill_src_{tag}", "dst": f"drill_dst_{tag}", "suffix": f"_drill_{tag}"}
    tool._exec(tool.PLATFORM, "createdb", "-U", "platform", names["src"])
    await migrate(HOST_DSN.format(names["src"]))
    store = tool._store()
    yield {"tool": tool, "store": store, "dir": tmp_path / "backup", **names}
    for database in (names["src"], names["dst"]):
        tool._exec(tool.PLATFORM, "dropdb", "-U", "platform", "--if-exists", database)
    for database in tool.TEMPORAL_DATABASES:
        tool._exec(
            tool.TEMPORAL, "dropdb", "-U", "temporal", "--if-exists", database + names["suffix"]
        )


async def seed(dsn, store, name):
    from platform_db import Database
    from platform_db.ledger import Ledger
    from platform_db.runs import RunIndex

    db = await Database.connect(dsn, role="agent_builder_app")
    try:
        tenant = await db.create_tenant(name)
        async with db.tenant(tenant) as conn:
            await conn.execute(
                "INSERT INTO principals (tenant_id, kind, external_id)"
                " VALUES (app_tenant(), 'user', $1)",
                f"{name}-member",
            )
        await Ledger(db).grant(tenant, 25, reason="drill")
        await RunIndex(db).admit(
            tenant,
            f"exec_{name}",
            agent_id="reply-approval",
            agent_version="1.0.0",
            principal_id=f"{name}-member",
            principal_kind="user",
            idempotency_key=None,
            deadline_at=datetime.now(UTC) + timedelta(hours=1),
        )
    finally:
        await db.close()
    store.put(f"tenants/{tenant}/drill.txt", f"{name}'s document".encode())
    return tenant


async def test_a_restore_brings_the_platform_back_and_deletions_since_are_applied_again(drill, env):
    from agent_worker.deletion import (
        DELETIONS,
        DeletionActivities,
        build_deletion_worker,
        delete_tenant,
        reapply_deletions,
        record_deletion,
    )
    from platform_db import Database
    from platform_db.deletion import Deletion
    from platform_db.ledger import Ledger

    tool, store = drill["tool"], drill["store"]
    src, dst = HOST_DSN.format(drill["src"]), HOST_DSN.format(drill["dst"])
    acme, globex = await seed(src, store, "acme"), await seed(src, store, "globex")

    manifest = tool.backup(
        drill["dir"],
        platform_db=drill["src"],
        prefixes=(f"tenants/{acme}/", f"tenants/{globex}/"),
    )
    assert manifest["objects"] == 2 and manifest["row_counts"]["principals"] == 2
    assert {"roles.sql", "platform.dump", "temporal.dump", "temporal_visibility.dump"} <= set(
        manifest["files"]
    )

    # After the backup, Acme is deleted, as the deletion workflow does it.
    app = await Database.connect(src, role="agent_builder_app")
    deletion = Deletion(app)
    await deletion.begin_tenant(acme)
    await deletion.delete_tenant_rows(acme)
    store.delete_prefix(f"tenants/{acme}/")
    await deletion.finish_tenant(acme)
    record_deletion(store, acme)
    await app.close()

    opened = []
    try:
        # Restored: everything as it was backed up, Acme included.
        tool.restore(drill["dir"], platform_db=drill["dst"], temporal_suffix=drill["suffix"])
        assert tool.verify(drill["dir"], platform_db=drill["dst"]) == {}
        owner = await Database.connect(dst)
        restored = await Database.connect(dst, role="agent_builder_app")
        opened.extend([owner, restored])
        async with owner.pool.acquire() as conn:
            assert (
                await conn.fetchval("SELECT status FROM tenants WHERE id = $1", uuid.UUID(acme))
                == "active"
            )
        assert store.get(f"tenants/{acme}/drill.txt") == b"acme's document"
        assert (
            await Ledger(restored).balance(globex)
        ).available == 25  # the platform works from it
        temporal_tables = tool._sql(
            tool.TEMPORAL,
            "temporal" + drill["suffix"],
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'",
        )
        assert int(temporal_tables[0]) > 10  # Temporal's schema came back too

        # Deletions since the backup are applied again, by the usual durable workflow.
        queue = f"dq-{uuid.uuid4().hex[:8]}"
        activities = DeletionActivities(
            deletion=Deletion(restored), objects=store, client=env.client
        )
        async with build_deletion_worker(
            env.client, activities, task_queue=queue, max_cached_workflows=0
        ):
            started = await reapply_deletions(owner, store, env.client, task_queue=queue)
            assert acme in started and globex not in started
            await (await delete_tenant(env.client, acme, task_queue=queue)).result()
            assert acme not in await reapply_deletions(owner, store, env.client, task_queue=queue)
        async with owner.pool.acquire() as conn:
            assert (
                await conn.fetchval("SELECT status FROM tenants WHERE id = $1", uuid.UUID(acme))
                == "deleted"
            )
        assert await Deletion(restored).remaining_rows(acme) == {}
        assert store.list_prefix(f"tenants/{acme}/") == []
        # Globex is exactly as it was backed up.
        assert await Deletion(restored).remaining_rows(globex) != {}
        assert store.get(f"tenants/{globex}/drill.txt") == b"globex's document"
        assert (await Ledger(restored).balance(globex)).available == 25
    finally:
        for db in opened:  # closed, so the drill's databases can be dropped
            await db.close()
        for tenant in (acme, globex):
            store.delete_prefix(f"tenants/{tenant}/")
            for key in store.list_prefix(f"{DELETIONS}{tenant}"):
                store.delete(key)  # the drill's own deletion records only


def test_a_changed_backup_is_refused(tmp_path):
    import json

    import backup as tool

    manifest = {"files": {"platform.dump": {"sha256": "0000", "bytes": 1}}, "row_counts": {}}
    (tmp_path / "manifest.json").write_text(json.dumps({**manifest, "temporal": False}))
    (tmp_path / "platform.dump").write_bytes(b"x")
    with pytest.raises(tool.BackupError, match="changed"):
        tool.check_files(tmp_path)
