"""Triggers' store (ADR 0018): owners, authorization, and counting failures in a row."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.triggers import KEPT_FIRINGS, TriggerStore

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


@pytest_asyncio.fixture
async def store():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    tenant = await db.create_tenant("Acme")
    yield TriggerStore(db), tenant
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def on(store, tenant, owner="olga"):
    return await store.turn_on(
        tenant, "digest", "nightly", kind="schedule", version="1.0.0",
        config={"schedule": {"cron": "0 9 * * *"}}, owner_id=owner,
        owner_roles=["operator", "member"], approver_roles=[],
        authorized_until=datetime.now(UTC) + timedelta(days=30),
    )  # fmt: skip


async def test_failures_count_in_a_row_once_each_and_a_success_resets_them(store):
    store, tenant = store
    await on(store, tenant)
    record = store.record
    assert await record(tenant, "digest", "nightly", "k1", "failed") == 1
    assert await record(tenant, "digest", "nightly", "k1", "failed") == 1  # retried: once
    assert await record(tenant, "digest", "nightly", "k2", "refused", reason="no credit") == 2
    assert await record(tenant, "digest", "nightly", "k3", "started") == 2  # not an outcome
    assert await record(tenant, "digest", "nightly", "k3", "succeeded") == 0
    assert await record(tenant, "digest", "nightly", "k4", "skipped") == 0
    firings = await store.firings(tenant, "digest", "nightly")
    assert [f["outcome"] for f in firings][:2] == ["skipped", "succeeded"]


async def test_turning_it_on_again_renews_it_and_can_hand_it_over(store):
    store, tenant = store
    await on(store, tenant)
    await store.record(tenant, "digest", "nightly", "k1", "failed")
    await store.pause(tenant, "digest", "nightly", "3 runs in a row failed")
    await store.save_position(tenant, "digest", "nightly", {"history_id": "42"})
    row = await on(store, tenant, owner="sam")
    assert (row.state, row.paused_reason, row.failures, row.owner_id) == ("on", None, 0, "sam")
    assert row.position == {"history_id": "42"}  # a poll's place is kept
    assert await store.list(tenant, owner_id="olga") == []
    assert [r.name for r in await store.list(tenant, owner_id="sam")] == ["nightly"]


async def test_only_its_newest_firings_are_kept(store):
    store, tenant = store
    await on(store, tenant)
    for i in range(KEPT_FIRINGS + 5):
        await store.record(tenant, "digest", "nightly", f"k{i:04d}", "succeeded")
    assert len(await store.firings(tenant, "digest", "nightly", limit=500)) == KEPT_FIRINGS
