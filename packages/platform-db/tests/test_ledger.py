"""The usage ledger (ADR 0011 §4, #126; acceptance #29, #30, #31, #33)."""

import asyncio
import os
import uuid
from decimal import Decimal

import asyncpg
import pytest
import pytest_asyncio

from platform_db import Database, connect, migrate
from platform_db.deletion import Deletion
from platform_db.ledger import InsufficientCredits, Ledger, LedgerError, Operation, Usage

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL to test against PostgreSQL"
)


@pytest_asyncio.fixture
async def ledger():
    schema = f"test_{uuid.uuid4().hex[:12]}"
    await migrate(DATABASE_URL, schema=schema)
    db = await Database.connect(DATABASE_URL, schema=schema, role="agent_builder_app")
    ledger = Ledger(db)
    ledger.schema = schema
    ledger.acme = await db.create_tenant("Acme")
    ledger.globex = await db.create_tenant("Globex")
    yield ledger
    await db.close()
    conn = await connect(DATABASE_URL)
    try:
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await conn.close()


def op(n="1", **kw):
    return Operation(
        operation_id=f"op-{n}",
        execution_id="exec_1",
        agent_id="support-triage",
        agent_version="1.0.0",
        node_id="classify",
        attempt=1,
        **kw,
    )


async def test_concurrent_reservations_cannot_overdraw_an_account(ledger):
    """Acceptance #29: 20 holds of 1 credit race for 5 credits; exactly 5 succeed."""
    await ledger.grant(ledger.acme, 5, reason="test credits")

    async def hold(i):
        try:
            await ledger.reserve(ledger.acme, op(str(i)), 1)
            return True
        except InsufficientCredits:
            return False

    results = await asyncio.gather(*(hold(i) for i in range(20)))
    assert results.count(True) == 5
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held, balance.available) == (5, 5, 0)


async def test_settling_charges_the_actual_cost_and_releases_the_rest(ledger):
    """Acceptance #31."""
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await ledger.reserve(ledger.acme, op(), Decimal("2.5"))
    assert (await ledger.balance(ledger.acme)).available == Decimal("7.5")
    settled = await ledger.settle(
        ledger.acme,
        "op-1",
        Usage(key="chatcmpl-1", cost=Decimal("0.4"), provider="local", model_id="m",
              input_tokens=95, output_tokens=13),
    )  # fmt: skip
    assert settled.status == "settled"
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held, balance.available) == (
        Decimal("9.6"),
        0,
        Decimal("9.6"),
    )


async def test_a_duplicate_usage_event_does_not_double_charge(ledger):
    """Acceptance #30: the same event delivered twice, and a retried settle."""
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await ledger.reserve(ledger.acme, op(), 1)
    usage = Usage(key="chatcmpl-1", cost=Decimal("0.3"))
    first = await ledger.settle(ledger.acme, "op-1", usage)
    again = await ledger.settle(ledger.acme, "op-1", usage)
    assert first == again
    assert (await ledger.balance(ledger.acme)).balance == Decimal("9.7")
    # A different event for an already-settled operation is a mistake, not a charge.
    with pytest.raises(LedgerError, match="already settled"):
        await ledger.settle(ledger.acme, "op-1", Usage(key="chatcmpl-2", cost=1))
    assert (await ledger.balance(ledger.acme)).balance == Decimal("9.7")


async def test_reserving_the_same_operation_again_holds_once(ledger):
    await ledger.grant(ledger.acme, 3, reason="test credits")
    first = await ledger.reserve(ledger.acme, op(), 2)
    again = await ledger.reserve(ledger.acme, op(), 2)
    assert first == again and (await ledger.balance(ledger.acme)).held == 2


async def test_released_and_pending_holds(ledger):
    await ledger.grant(ledger.acme, 3, reason="test credits")
    await ledger.reserve(ledger.acme, op("a"), 1)
    await ledger.reserve(ledger.acme, op("b"), 1)
    assert (await ledger.release(ledger.acme, "op-a")).status == "released"
    assert (await ledger.release(ledger.acme, "op-a")).status == "released"  # idempotent
    # Unknown outcome: the full hold stays, never zero (#32).
    assert (await ledger.mark_pending(ledger.acme, "op-b")).status == "pending"
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held) == (3, 1)
    # A pending hold can still be settled once its usage is known.
    await ledger.settle(ledger.acme, "op-b", Usage(key="late", cost=Decimal("0.5")))
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held) == (Decimal("2.5"), 0)


async def test_every_charge_traces_to_its_run_and_provider_event(ledger):
    """Acceptance #33: tenant, payer, agent version, execution, node, operation, event."""
    await ledger.grant(ledger.acme, 5, reason="test credits")
    await ledger.reserve(ledger.acme, op(), 1)
    await ledger.settle(ledger.acme, "op-1", Usage(key="chatcmpl-9", cost=Decimal("0.2")))
    [usage] = [e for e in await ledger.entries(ledger.acme) if e["kind"] == "usage"]
    assert usage["tenant_id"] == ledger.acme
    assert str(usage["account_id"]) == await ledger.account(ledger.acme)  # the payer
    assert (usage["agent_id"], usage["agent_version"]) == ("support-triage", "1.0.0")
    assert (usage["execution_id"], usage["node_id"]) == ("exec_1", "classify")
    assert (usage["operation_id"], usage["provider_event_id"]) == ("op-1", "chatcmpl-9")
    assert usage["credits"] == Decimal("-0.2")


async def test_grants_and_adjustments_are_idempotent_entries(ledger):
    await ledger.grant(ledger.acme, 5, reason="monthly credits", key="grant-2026-11")
    await ledger.grant(ledger.acme, 5, reason="monthly credits", key="grant-2026-11")
    await ledger.adjust(ledger.acme, "-0.5", reason="a late provider charge", key="adj-1")
    await ledger.adjust(ledger.acme, "-0.5", reason="a late provider charge", key="adj-1")
    assert (await ledger.balance(ledger.acme)).balance == Decimal("4.5")
    kinds = [e["kind"] for e in await ledger.entries(ledger.acme)]
    assert kinds == ["grant", "adjustment"]


async def test_the_ledger_is_append_only(ledger):
    await ledger.grant(ledger.acme, 5, reason="test credits")
    # The app role can't edit entries at all; the trigger stops deletes (and edits by
    # any role that could).
    async with ledger.db.tenant(ledger.acme) as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("UPDATE ledger_entries SET amount = 999")
    async with ledger.db.tenant(ledger.acme) as conn:
        with pytest.raises(asyncpg.RestrictViolationError, match="append-only"):
            await conn.execute("DELETE FROM ledger_entries")
    # Even the database's admin, which may write the table, can't rewrite history.
    schema = ledger.schema
    admin = await connect(DATABASE_URL)
    try:
        await admin.execute(f'SET search_path TO "{schema}"')
        with pytest.raises(asyncpg.RestrictViolationError, match="append-only"):
            await admin.execute("UPDATE ledger_entries SET amount = 999")
    finally:
        await admin.close()
    assert (await ledger.balance(ledger.acme)).balance == 5


async def test_one_tenant_cant_see_or_spend_anothers_credits(ledger):
    await ledger.grant(ledger.acme, 5, reason="test credits")
    assert (await ledger.balance(ledger.globex)).available == 0
    with pytest.raises(InsufficientCredits):
        await ledger.reserve(ledger.globex, op(), 1)
    assert await ledger.entries(ledger.globex) == []
    async with ledger.db.tenant(ledger.globex) as conn:
        assert await conn.fetchval("SELECT count(*) FROM ledger_entries") == 0
        assert await conn.fetchval("SELECT count(*) FROM credit_accounts WHERE tenant_id = $1",
                                   uuid.UUID(ledger.acme)) == 0  # fmt: skip


async def test_tenant_deletion_removes_the_ledger_too(ledger):
    await ledger.grant(ledger.acme, 5, reason="test credits")
    await ledger.reserve(ledger.acme, op(), 1)
    await ledger.settle(ledger.acme, "op-1", Usage(key="e1", cost=Decimal("0.1")))
    deletion = Deletion(ledger.db)
    await deletion.begin_tenant(ledger.acme)
    await deletion.delete_tenant_rows(ledger.acme)
    assert await deletion.remaining_rows(ledger.acme) == {}


# --- uncertain charges (#128, acceptance #32) -------------------------------------------------


async def pending_hold(ledger, n="p", credits=2):
    await ledger.reserve(ledger.acme, op(n), credits)
    await ledger.mark_pending(ledger.acme, f"op-{n}")


async def age(ledger, operation_id, hours):
    """Make a pending hold look older (the settlement window is in real time)."""
    admin = await connect(DATABASE_URL)
    try:
        await admin.execute(f'SET search_path TO "{ledger.schema}"')
        await admin.execute(
            "UPDATE reservations SET pending_since = now() - make_interval(hours => $2)"
            " WHERE operation_id = $1",
            operation_id,
            hours,
        )
    finally:
        await admin.close()


async def test_an_unknown_charge_is_never_zero_until_reconciled(ledger):
    """Acceptance #32: a pending hold keeps its full amount; it's charged in full once
    the settlement window passes, unless someone reconciles it first."""
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await pending_hold(ledger, "old")
    await pending_hold(ledger, "new")
    assert (await ledger.balance(ledger.acme)).available == 6  # both held in full
    await age(ledger, "op-old", 25)
    settled = await ledger.settle_overdue_everywhere()
    assert settled == {ledger.acme: ["op-old"]}
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held) == (8, 2)  # charged the full hold; the other waits
    [overdue] = [e for e in await ledger.entries(ledger.acme) if e["kind"] == "usage"]
    assert overdue["usage_event_key"] == "overdue:op-old"
    async with ledger.db.tenant(ledger.acme) as conn:
        resolved = await conn.fetchrow(
            "SELECT resolved_by, resolution FROM reservations WHERE operation_id = 'op-old'"
        )
    assert resolved["resolved_by"] == "settlement window"
    assert await ledger.settle_overdue_everywhere() == {}  # once only


async def test_an_operator_reconciles_a_pending_charge(ledger):
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await pending_hold(ledger, "a")
    await pending_hold(ledger, "b")
    charged = await ledger.reconcile(
        ledger.acme, "op-a", charged="0.7", by="ops@acme", reason="the provider's invoice"
    )
    free = await ledger.reconcile(
        ledger.acme, "op-b", charged=0, by="ops@acme", reason="the request never reached it"
    )
    assert (charged.status, free.status) == ("settled", "released")
    balance = await ledger.balance(ledger.acme)
    assert (balance.balance, balance.held) == (Decimal("9.3"), 0)
    with pytest.raises(LedgerError, match="not pending"):
        await ledger.reconcile(ledger.acme, "op-a", charged=1, by="ops@acme", reason="again")
    async with ledger.db.tenant(ledger.acme) as conn:
        rows = await conn.fetch("SELECT resolved_by, resolution FROM reservations ORDER BY 1")
    assert {r["resolved_by"] for r in rows} == {"ops@acme"}


async def test_a_late_provider_usage_settles_a_pending_charge(ledger):
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await pending_hold(ledger, "late")
    await ledger.settle(ledger.acme, "op-late", Usage(key="chatcmpl-late", cost=Decimal("0.3")))
    assert (await ledger.balance(ledger.acme)).balance == Decimal("9.7")
    assert await ledger.pending(ledger.acme) == []


async def test_a_runs_exposure_and_its_pending_charges_are_visible(ledger):
    """Acceptance #34: after a limit or a cancellation, a run can be charged at most what
    it has been charged plus what it still holds."""
    await ledger.grant(ledger.acme, 10, reason="test credits")
    await ledger.reserve(ledger.acme, op("1"), 1)
    await ledger.settle(ledger.acme, "op-1", Usage(key="e1", cost=Decimal("0.4")))
    await ledger.reserve(ledger.acme, op("2"), 2)  # in flight
    await pending_hold(ledger, "3", credits=3)  # outcome unknown
    exposure = await ledger.exposure(ledger.acme, "exec_1")
    assert (exposure.charged, exposure.held, exposure.pending) == (Decimal("0.4"), 2, 3)
    assert exposure.at_most == Decimal("5.4")
    [pending] = await ledger.pending(ledger.acme, execution_id="exec_1")
    assert pending["operation_id"] == "op-3" and pending["credits"] == 3
