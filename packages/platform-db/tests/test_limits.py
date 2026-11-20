"""Model limits across workers (ADR 0011 §6, #129)."""

import asyncio
import os
import uuid
from decimal import Decimal

import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.ledger import BudgetExhausted, Ledger, Operation, Usage
from platform_db.limits import ProviderLimits, RateLimited

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)


@pytest_asyncio.fixture
async def dbs():
    """The app's database, and an operator's (the owner) that may set limits."""
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    app = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    operator = await Database.connect(DATABASE_URL, schema=schema)
    yield app, operator
    await app.close()
    await operator.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


async def test_a_provider_with_no_limits_is_unlimited(dbs):
    app, _ = dbs
    assert await ProviderLimits(app).acquire("local") is None


async def test_concurrent_calls_are_capped_across_workers(dbs):
    app, operator = dbs
    await ProviderLimits(operator).set("local", max_concurrent=3)
    workers = [ProviderLimits(app) for _ in range(4)]  # four workers, one database

    async def take(limits):
        try:
            return await limits.acquire("local")
        except RateLimited:
            return None

    leases = await asyncio.gather(*(take(workers[i % 4]) for i in range(12)))
    held = [lease for lease in leases if lease is not None]
    assert len(held) == 3
    with pytest.raises(RateLimited, match="in flight") as refused:
        await workers[0].acquire("local")
    assert refused.value.retry_after > 0
    await workers[1].release(held[0])
    assert await workers[2].acquire("local") is not None  # a returned slot is free again


async def test_a_dead_workers_slot_expires(dbs):
    app, operator = dbs
    await ProviderLimits(operator).set("local", max_concurrent=1)
    crashed = ProviderLimits(app, lease_seconds=0.2)
    await crashed.acquire("local")  # and never released
    with pytest.raises(RateLimited):
        await ProviderLimits(app).acquire("local")
    await asyncio.sleep(0.3)
    assert await ProviderLimits(app).acquire("local") is not None


async def test_requests_per_minute_is_a_shared_bucket_with_a_retry_after(dbs):
    app, operator = dbs
    await ProviderLimits(operator).set("local", requests_per_minute=60)  # a burst of 10
    limits = ProviderLimits(app)
    taken = 0
    with pytest.raises(RateLimited, match="requests a minute") as refused:
        for _ in range(20):
            lease = await limits.acquire("local")
            await limits.release(lease)
            taken += 1
    assert 10 <= taken < 12  # the burst, and whatever refilled meanwhile
    assert 0 < refused.value.retry_after <= 1.0  # one request a second refills


async def test_the_app_cant_change_the_limits(dbs):
    app, _ = dbs
    import asyncpg

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await ProviderLimits(app).set("local", max_concurrent=1000)


# --- tenant budgets -----------------------------------------------------------------------


async def test_a_tenants_daily_budget_caps_concurrent_holds(dbs):
    app, _ = dbs
    ledger = Ledger(app)
    tenant = await app.create_tenant("Acme")
    await ledger.grant(tenant, 100, reason="plenty")
    await ledger.set_budget(tenant, daily=5)

    async def hold(i):
        try:
            await ledger.reserve(tenant, Operation(f"op-{i}"), 1)
            return True
        except BudgetExhausted:
            return False

    results = await asyncio.gather(*(hold(i) for i in range(12)))
    assert results.count(True) == 5  # 100 credits, but 5 a day
    # Settled spend counts too: what's charged today, plus what's still held.
    await ledger.settle(tenant, "op-0", Usage(key="e0", cost=Decimal("0.5")))
    await ledger.reserve(tenant, Operation("op-more"), Decimal("0.5"))  # 0.5 + 4 + 0.5 = 5
    with pytest.raises(BudgetExhausted, match="daily budget"):
        await ledger.reserve(tenant, Operation("op-over"), Decimal("0.01"))


async def test_a_monthly_budget_and_no_budget(dbs):
    app, _ = dbs
    ledger = Ledger(app)
    tenant = await app.create_tenant("Acme")
    await ledger.grant(tenant, 100, reason="plenty")
    await ledger.reserve(tenant, Operation("op-free"), 50)  # no budget: only the balance
    await ledger.set_budget(tenant, monthly=60)
    with pytest.raises(BudgetExhausted, match="monthly budget"):
        await ledger.reserve(tenant, Operation("op-month"), 11)
    await ledger.reserve(tenant, Operation("op-fits"), 10)
