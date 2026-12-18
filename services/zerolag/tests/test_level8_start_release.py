"""Level 8 plan 3, Task 2: one way to start and release an improvement (the owner's routes and
the loop use the same code), and the daily budget for automatic work."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_improve_api import FIXED, _reviewed
from test_improve_run import FakeRuns, _old_stamp, _setup
from test_level8_watch import _agent, _event, _watches

from zerolag.accounts.models import User
from zerolag.autonomy import budget, history, watch
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.models import AgentAutonomy
from zerolag.improve import release, start
from zerolag.improve import run as improve_run
from zerolag.improve.models import Improvement
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import issue_token
from zerolag.versions import runs
from zerolag.versions.models import AgentChange


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def _now() -> datetime:
    return datetime.now(UTC)


async def _both(app, c, pid) -> tuple[tuple[int, str], tuple[int, str]]:
    """The route's answer and the shared start's refusal, as (status, sentence)."""
    r = await c.post(f"/api/projects/{pid}/improvements", json={})
    with pytest.raises(start.Refused) as e:
        await start.start(app, pid, "fixes")
    return (r.status_code, r.json()["detail"]), (e.value.status, e.value.sentence)


async def test_route_start_and_shared_start_refuse_alike(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)

    # the run slot is busy
    assert runs.reserve(pid)
    try:
        route, shared = await _both(app, c, pid)
    finally:
        runs.release(pid)
    assert route == shared == (409, runs.BUSY)

    # a proposal is waiting for review
    async with app.state.sessionmaker() as s:
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="review"))
        await s.commit()
    route, shared = await _both(app, c, pid)
    assert route == shared == (409, "Approve or discard the proposal that's waiting first.")
    async with app.state.sessionmaker() as s:
        for row in await s.scalars(select(Improvement).where(Improvement.project_id == pid)):
            await s.delete(row)
        await s.commit()

    # the shared start starts one, with its trigger
    row = await start.start(app, pid, "fixes")
    assert (row.status, row.trigger, row.attempt) == ("running", "fixes", 1)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    async with app.state.sessionmaker() as s:
        for row in await s.scalars(select(Improvement).where(Improvement.project_id == pid)):
            await s.delete(row)
        await s.commit()

    # no saved cases
    saved = (await c.get(f"/api/projects/{pid}/cases")).json()["cases"]
    for case in saved:
        assert (await c.delete(f"/api/projects/{pid}/cases/{case['id']}")).status_code == 204
    route, shared = await _both(app, c, pid)
    assert (
        route
        == shared
        == (
            409,
            "Add saved test cases first: Improve needs them to measure the change.",
        )
    )

    # an older template
    await _old_stamp(app, v2.build_id)
    route, shared = await _both(app, c, pid)
    assert (
        route
        == shared
        == (
            409,
            "Rebuild the agent on the latest template first, then improve it.",
        )
    )
    async with app.state.sessionmaker() as s:
        assert not list(await s.scalars(select(Improvement).where(Improvement.project_id == pid)))
    assert not runs.busy(pid)
    await c.aclose()


async def test_release_refuses_an_unknown_releaser_even_without_asserts(app):
    with pytest.raises(ValueError):
        await release.release(app, "no-such-proposal", "someone", False)


async def test_release_by_agent_records_actor_and_reason(app, monkeypatch):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    # the agent releases only at Automatic (read under the agent's lock)
    with pytest.raises(release.Refused) as e:
        await release.release(app, iid, "agent", False)
    assert e.value.sentence == "It no longer releases its own improvements."
    async with app.state.sessionmaker() as s:
        (await autonomy_store.ensure_row(s, pid, oid)).standing = "automatic"
        await s.commit()
    notice = await release.release(app, iid, "agent", False)
    assert notice is None
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid, AgentChange.kind == "version")
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
    assert (row.status, row.released_by, row.version_number) == ("approved", "agent", v2.number + 1)
    assert (change.actor, change.version_number) == ("agent", v2.number + 1)
    assert change.reason == "Released by itself: it met the release standard."
    # a second release of the same proposal is refused, as the route refuses it
    with pytest.raises(release.Refused) as e:
        await release.release(app, iid, "agent", False)
    assert (e.value.status, e.value.sentence) == (
        409,
        "Only a proposal waiting for review can be approved.",
    )
    await c.aclose()

    # the owner's approval through the route records the owner
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(f"/api/projects/{pid}/improvements/{iid}/approve", json={})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid, AgentChange.kind == "version")
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
    assert row.released_by == "owner"
    assert (change.actor, change.reason) == ("owner", None)
    await c.aclose()


async def test_automatic_release_is_watched_but_rollback_is_not(app):
    released = _now() - timedelta(hours=3)
    # an automatic release (the agent, not a rollback) is watched like the owner's approval
    pid, owner, _b1, _b2 = await _agent(app)
    await _event(app, pid, owner, 1, released - timedelta(days=10))
    async with app.state.sessionmaker() as s:
        e = await history.record_live(s, pid, owner, 2, None, "agent")
        e.at = released
        assert e.rollback is False
        await s.commit()
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.version_number, w.kind, w.stage) == (2, "rules", "watching")

    # the agent's own rollback isn't
    pid, owner, _b1, _b2 = await _agent(app)
    await _event(app, pid, owner, 2, released - timedelta(days=10))
    async with app.state.sessionmaker() as s:
        e = await history.record_live(s, pid, owner, 1, None, "agent", rollback=True)
        e.at = released
        await s.commit()
    await watch.advance(app, pid, _now())
    assert await _watches(app, pid) == []


async def _spend(app, oid: str, usd: str) -> None:
    async with app.state.sessionmaker() as s:
        _, token = await issue_token(s, oid, "dev", "laptop")
        s.add(
            UsageEvent(
                owner_id=oid,
                token_id=token.id,
                model_id=app.state.settings.builder_model,
                cost_usd=Decimal(usd),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=_now(),
            )
        )
        await s.commit()


async def test_budget_stops_at_a_quarter_of_the_cap(app):
    assert (budget.BUDGET_SHARE, budget.MAX_PER_DAY) == (0.25, 1)
    pid, oid, _b1, _b2 = await _agent(app)
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = Decimal("20.00")
        await s.commit()
    assert await budget.can_spend(app, oid, _now()) is True
    await _spend(app, oid, "4.99")
    assert await budget.can_spend(app, oid, _now()) is True
    await _spend(app, oid, "0.01")
    assert await budget.can_spend(app, oid, _now()) is False  # $5.00: a quarter of $20
    assert pid


async def test_one_automatic_improvement_per_day(app):
    pid, oid, _b1, _b2 = await _agent(app)
    day = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    async with app.state.sessionmaker() as s:
        row = await autonomy_store.ensure_row(s, pid, oid)
        assert await budget.take_slot(s, row, day) is True
        assert await budget.take_slot(s, row, day + timedelta(hours=14)) is False
        await s.commit()
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
        assert (row.auto_day, row.auto_started) == (day.date(), 1)
        assert await budget.take_slot(s, row, day + timedelta(days=1)) is True  # a new UTC day
        assert (row.auto_day, row.auto_started) == ((day + timedelta(days=1)).date(), 1)
        await s.commit()
