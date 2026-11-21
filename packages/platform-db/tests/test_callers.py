"""Limits per caller and per tenant (ADR 0012 §6, #140)."""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.callers import CallerLimits
from platform_db.limits import RateLimited
from platform_db.runs import RunIndex

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


@pytest_asyncio.fixture
async def db():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    database = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    database.test_schema = schema
    yield database, [await database.create_tenant("Acme"), await database.create_tenant("Globex")]
    await database.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def taken(limits, tenant, caller, n):
    ok = 0
    for _ in range(n):
        try:
            await limits.take(tenant, caller)
            ok += 1
        except RateLimited:
            pass
    return ok


async def test_each_caller_has_its_own_bucket(db):
    database, (acme, globex) = db
    limits = CallerLimits(database, requests_per_minute=60)  # a burst of 10
    assert await taken(limits, acme, "key:1", 15) == 10
    with pytest.raises(RateLimited) as refused:
        await limits.take(acme, "key:1")
    assert refused.value.retry_after >= 1
    assert await taken(limits, acme, "user:alice", 3) == 3  # another caller
    assert await taken(limits, globex, "key:1", 3) == 3  # another tenant's "key:1"


async def test_the_bucket_refills(db):
    database, (acme, _) = db
    limits = CallerLimits(database, requests_per_minute=60)  # 1 a second, burst 10
    assert await taken(limits, acme, "key:1", 12) == 10
    await asyncio.sleep(1.2)
    assert await taken(limits, acme, "key:1", 3) == 1


async def test_concurrent_requests_cant_overspend_a_bucket(db):
    database, (acme, _) = db
    limits = CallerLimits(database, requests_per_minute=60)

    async def one():
        try:
            await limits.take(acme, "key:1")
            return True
        except RateLimited:
            return False

    results = await asyncio.gather(*(one() for _ in range(25)))
    assert sum(results) == 10


async def test_a_tenants_own_settings_override_the_defaults(db):
    database, (acme, globex) = db
    limits = CallerLimits(database, requests_per_minute=60, max_active_runs=100)
    with pytest.raises(Exception, match="permission denied"):  # the app may only read them
        await limits.set(acme, requests_per_minute=6)
    operator = CallerLimits(await Database.connect(DATABASE_URL, schema=database.test_schema))
    await operator.set(acme, requests_per_minute=6, max_active_runs=3, plan={"max_cost_credits": 1})
    mine = await limits.limits(acme)
    assert (mine.requests_per_minute, mine.max_active_runs, mine.plan) == (
        6, 3, {"max_cost_credits": 1})  # fmt: skip
    assert (await limits.limits(globex)).max_active_runs == 100  # the default
    assert await taken(limits, acme, "key:1", 5) == 1  # a burst of 1 at 6 a minute
    with pytest.raises(ValueError):
        await operator.set(acme, plan={"max_nesting_depth": 1})
    with pytest.raises(ValueError):
        await operator.set(acme, plan={"max_cost_credits": 0})
    await operator.db.close()


async def admit(index, tenant, execution_id, max_active):
    await index.admit(
        tenant,
        execution_id,
        agent_id="triage",
        agent_version="1.0.0",
        principal_id="alice",
        principal_kind="user",
        idempotency_key=None,
        deadline_at=datetime.now(UTC) + timedelta(minutes=2),
        max_active=max_active,
    )


async def test_a_tenant_has_at_most_its_active_runs(db):
    database, (acme, globex) = db
    index = RunIndex(database)
    await admit(index, acme, "exec_1", 2)
    await admit(index, acme, "exec_2", 2)
    with pytest.raises(RateLimited):
        await admit(index, acme, "exec_3", 2)
    await admit(index, acme, "exec_1", 2)  # a retry joins its run; it isn't a new one
    await admit(index, globex, "exec_g", 2)  # another tenant's runs don't count
    await index.finished(acme, "exec_1", "succeeded", None)
    await admit(index, acme, "exec_3", 2)  # a finished run frees its slot
    await index.observe(acme, "exec_3", "waiting")
    with pytest.raises(RateLimited):  # a run waiting on an approval is still active
        await admit(index, acme, "exec_4", 2)


async def test_concurrent_admissions_cant_exceed_the_cap(db):
    database, (acme, _) = db
    index = RunIndex(database)

    async def one(i):
        try:
            await admit(index, acme, f"exec_{i}", 3)
            return True
        except RateLimited:
            return False

    assert sum(await asyncio.gather(*(one(i) for i in range(12)))) == 3
