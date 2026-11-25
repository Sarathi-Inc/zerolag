"""The runs index (ADR 0012 §4, #139)."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.runs import RunIndex

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


@pytest_asyncio.fixture
async def runs():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenants = [await db.create_tenant("Acme"), await db.create_tenant("Globex")]
    yield RunIndex(db), tenants
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def admit(index, tenant, execution_id, *, principal="alice", agent="triage"):
    await index.admit(
        tenant,
        execution_id,
        agent_id=agent,
        agent_version="1.0.0",
        principal_id=principal,
        principal_kind="user",
        idempotency_key=None,
        deadline_at=datetime.now(UTC) + timedelta(minutes=2),
    )


async def test_a_finished_run_isnt_moved_back_by_a_stale_observation(runs):
    index, (acme, _) = runs
    await admit(index, acme, "exec_1")
    await admit(index, acme, "exec_1")  # a retry joins the same row
    await index.observe(acme, "exec_1", "waiting")
    assert (await index.get(acme, "exec_1")).status == "waiting"
    await index.finished(acme, "exec_1", "cancelled", "cancelled")
    await index.observe(acme, "exec_1", "running")  # a gateway's older view arrives late
    row = await index.get(acme, "exec_1")
    assert (row.status, row.reason) == ("cancelled", "cancelled") and row.finished_at


async def test_search_filters_and_pages_newest_first(runs):
    index, (acme, globex) = runs
    for i in range(5):
        await admit(index, acme, f"exec_{i}", principal="bob" if i == 2 else "alice",
                    agent="notes" if i == 3 else "triage")  # fmt: skip
    await admit(index, globex, "exec_other")
    await index.finished(acme, "exec_4", "failed", "timeout")

    async def ids(**kw):
        rows, _ = await index.search(acme, **kw)
        return [r.execution_id for r in rows]

    assert await ids() == ["exec_4", "exec_3", "exec_2", "exec_1", "exec_0"]  # never Globex's
    assert await ids(principal_id="bob") == ["exec_2"]
    assert await ids(agent_id="notes") == ["exec_3"]
    assert await ids(agent_ids=["notes", "nothing"]) == ["exec_3"]
    assert await ids(status="failed") == ["exec_4"]
    seen, cursor = [], None
    while True:
        rows, cursor = await index.search(acme, limit=2, cursor=cursor)
        seen += [r.execution_id for r in rows]
        if cursor is None:
            break
    assert seen == ["exec_4", "exec_3", "exec_2", "exec_1", "exec_0"]
    with pytest.raises(ValueError):
        await index.search(acme, cursor="not-a-cursor")


async def test_a_run_records_where_it_was_started_from(runs):
    """#191: REST unless said otherwise; only the known channels."""
    index, (acme, _) = runs
    await admit(index, acme, "exec_rest")
    await index.admit(
        acme,
        "exec_mcp",
        agent_id="triage",
        agent_version="1.0.0",
        principal_id="alice",
        principal_kind="user",
        idempotency_key=None,
        deadline_at=datetime.now(UTC) + timedelta(minutes=2),
        channel="mcp",
    )
    assert (await index.get(acme, "exec_rest")).channel == "rest"
    found = await index.get(acme, "exec_mcp")
    assert found.channel == "mcp" and found.public()["channel"] == "mcp"
    with pytest.raises(Exception, match="check"):
        await index.admit(
            acme,
            "exec_fax",
            agent_id="triage",
            agent_version="1.0.0",
            principal_id="alice",
            principal_kind="user",
            idempotency_key=None,
            deadline_at=datetime.now(UTC) + timedelta(minutes=2),
            channel="fax",
        )


async def test_a_saved_state_never_gives_way_to_an_older_one(runs):
    """#239: saves can arrive out of order (a retried activity); the latest stays."""
    index, (acme, globex) = runs
    await admit(index, acme, "exec_1")
    assert (await index.get(acme, "exec_1")).state is None
    assert await index.save_state(acme, "exec_1", 1, b"admitted")
    assert await index.save_state(acme, "exec_1", 3, b"third", "waiting")
    assert not await index.save_state(acme, "exec_1", 2, b"second", "running")  # late
    row = await index.get(acme, "exec_1")
    assert (row.state, row.status) == (b"third", "waiting")
    assert await index.save_state(acme, "exec_1", 4, b"done", "failed", "timeout")
    row = await index.get(acme, "exec_1")
    assert (row.state, row.status, row.reason) == (b"done", "failed", "timeout")
    assert row.finished_at is not None
    assert "state" not in row.public()  # never shown as it is
    assert not await index.save_state(globex, "exec_1", 9, b"other tenant")  # not its run
    assert (await index.get(acme, "exec_1")).state == b"done"
