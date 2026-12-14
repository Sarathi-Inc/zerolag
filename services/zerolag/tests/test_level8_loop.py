"""Level 8 plan 3, Task 4: agents start improvements by themselves (fixes waiting, a weekly
re-run, drift), within a budget."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_improve_api import FIXED
from test_improve_run import FakeRuns, _items, _key, _setup  # noqa: F401  (fixture)
from test_level8_shadow import Scores, _approve, _candidate_model, _finished
from test_level8_shadow import _setup as _employee_setup
from test_level8_shadow import _watch as _shadow_watch
from test_level8_start_release import _spend

from zerolag.accounts.models import User
from zerolag.autonomy import loop, shadow, watch
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.models import AgentAutonomy, AgentRun
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.versions import runs
from zerolag.versions.models import CaseRun

ALL_PASS = {"a": True, "b": True, "c": True}
MONDAY = datetime(2026, 12, 14, tzinfo=UTC)  # a Monday


@pytest.fixture(autouse=True)
def _loop_on(monkeypatch):
    """The loop runs only with DBOS; tests drive it by hand."""
    monkeypatch.setattr(loop, "in_use", lambda app: True)


def _now() -> datetime:
    return datetime.now(UTC)


async def _agent(app, monkeypatch, live=None, cand=None, **reruns):
    """A built chat agent (v1, v2) with three saved cases a, b, c."""
    fr = FakeRuns(live or FIXED[0], cand or FIXED[1], **reruns)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    monkeypatch.setattr(runs, "run_saved", fr)
    await c.aclose()
    return oid, pid, v2, fr


async def _fixes(app, pid, oid, fr, letters: str) -> None:
    spec = [(f"{x}{i}", x, "case_added", None) for i, x in enumerate(letters)]
    await _items(app, pid, oid, fr.ids, spec)


async def _improvements(app, pid) -> list[Improvement]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Improvement)
                .where(Improvement.project_id == pid)
                .order_by(Improvement.created_at)
            )
        )


async def _idle() -> None:
    await asyncio.wait_for(improve_run.wait_idle(), 30)


async def _autonomy(app, pid) -> AgentAutonomy | None:
    async with app.state.sessionmaker() as s:
        return await s.get(AgentAutonomy, pid)


async def _case_runs(app, pid) -> int:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(func.count()).select_from(CaseRun).where(CaseRun.project_id == pid)
        )


def _slot_time(pid: str) -> datetime:
    weekday, hour = loop.weekly_slot(pid)
    return MONDAY + timedelta(days=weekday, hours=hour, minutes=5)


async def _last_run_passed(app, pid, oid, fr, number: int) -> None:
    """The version's last stored run passed every case."""
    await runs.store_run(
        app,
        pid,
        oid,
        number,
        [{"caseId": cid, "passed": True, "input": "x"} for cid in fr.ids.values()],
    )


async def test_three_waiting_fixes_start_an_improvement(app, monkeypatch):
    assert loop.FIXES_WAITING == 3 and loop.WEEK == timedelta(days=7)
    oid, pid, _v2, fr = await _agent(app, monkeypatch)
    await _fixes(app, pid, oid, fr, "bc")
    assert await loop.consider(app, pid, _now()) is None
    assert await _improvements(app, pid) == []

    await _fixes(app, pid, oid, fr, "a")
    assert await loop.consider(app, pid, _now()) == "fixes"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert (row.trigger, row.status) == ("fixes", "review")
    auto = await _autonomy(app, pid)
    assert (auto.auto_day, auto.auto_started) == (_now().date(), 1)


async def test_nothing_starts_while_a_proposal_waits(app, monkeypatch):
    oid, pid, v2, fr = await _agent(app, monkeypatch)
    await _fixes(app, pid, oid, fr, "abc")
    async with app.state.sessionmaker() as s:
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="review"))
        await s.commit()
    assert await loop.consider(app, pid, _now()) is None
    assert len(await _improvements(app, pid)) == 1
    assert (await _autonomy(app, pid)) is None or (await _autonomy(app, pid)).auto_started == 0


async def test_two_triggers_start_one_improvement(app, monkeypatch):
    oid, pid, v2, fr = await _agent(app, monkeypatch)
    await _fixes(app, pid, oid, fr, "abc")
    await _last_run_passed(app, pid, oid, fr, v2.number)  # the weekly re-run would break b
    at = _slot_time(pid)
    assert await loop.consider(app, pid, at) == "fixes"
    assert await loop.consider(app, pid, at) is None  # one is running
    await _idle()
    assert await loop.consider(app, pid, at + timedelta(minutes=5)) is None  # one in review
    assert [r.trigger for r in await _improvements(app, pid)] == ["fixes"]
    assert await _case_runs(app, pid) == 1  # the weekly re-run didn't run


async def test_weekly_rerun_triggers_on_a_case_that_broke(app, monkeypatch):
    oid, pid, v2, fr = await _agent(app, monkeypatch, live_rerun={"b": False, "c": True})
    await _last_run_passed(app, pid, oid, fr, v2.number)
    at = _slot_time(pid)
    # not its hour of the week: nothing runs
    assert await loop.consider(app, pid, at + timedelta(hours=1)) is None
    assert await _case_runs(app, pid) == 1

    assert await loop.consider(app, pid, at) == "weekly"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert row.trigger == "weekly"
    assert await _case_runs(app, pid) == 2  # the re-run is stored
    async with app.state.sessionmaker() as s:
        stored = await s.scalar(
            select(CaseRun).where(CaseRun.project_id == pid).order_by(CaseRun.created_at.desc())
        )
    # b and c failed; re-run, c passed (it only flickered) and b failed again
    assert fr.calls[1] == (fr.base, [fr.ids["b"], fr.ids["c"]])
    assert (stored.version_number, stored.status, stored.total, stored.passed) == (
        v2.number,
        "done",
        3,
        2,
    )
    assert (await _autonomy(app, pid)).weekly_at == at


async def test_weekly_rerun_without_a_break_starts_nothing(app, monkeypatch):
    # b and c fail now but failed before too (or pass when re-run): nothing broke
    oid, pid, v2, fr = await _agent(app, monkeypatch, live_rerun={"b": False, "c": True})
    await runs.store_run(
        app,
        pid,
        oid,
        v2.number,
        [
            {"caseId": fr.ids["a"], "passed": True},
            {"caseId": fr.ids["b"], "passed": False},
            {"caseId": fr.ids["c"], "passed": True},
        ],
    )
    at = _slot_time(pid)
    assert await loop.consider(app, pid, at) is None
    assert await _improvements(app, pid) == []
    assert await _case_runs(app, pid) == 2
    assert (await _autonomy(app, pid)).weekly_at == at
    # once a week: the next tick in the same hour, and the same hour next day, don't run it
    assert await loop.consider(app, pid, at + timedelta(minutes=5)) is None
    assert await _case_runs(app, pid) == 2
    assert not runs.busy(pid)


async def test_drift_triggers_when_the_live_version_gets_worse(app, monkeypatch):
    oid, pid, v2, _fr = await _agent(app, monkeypatch)
    now = _now()

    async def add_runs(start: datetime, count: int, failed: int, prefix: str) -> None:
        async with app.state.sessionmaker() as s:
            for i in range(count):
                s.add(
                    AgentRun(
                        project_id=pid,
                        run_id=f"{prefix}{i}",
                        version_number=v2.number,
                        created_at=start + timedelta(minutes=i),
                        failed=i < failed,
                    )
                )
            await s.commit()

    await add_runs(now - timedelta(days=10), 20, 1, "before")
    await add_runs(now - timedelta(days=3), 19, 8, "now")
    assert await loop.consider(app, pid, now) is None  # 19 runs: too few to judge
    await add_runs(now - timedelta(days=2), 1, 0, "more")
    assert await loop.consider(app, pid, now) == "drift"
    await _idle()
    assert [r.trigger for r in await _improvements(app, pid)] == ["drift"]
    assert oid


async def test_budget_crossed_stops_new_work_and_shadows(app, monkeypatch):
    gate = asyncio.Event()
    fr = FakeRuns(*FIXED, gate=gate)
    c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await c.aclose()
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = Decimal("20.00")
        await s.commit()
    await _fixes(app, pid, oid, fr, "abc")
    assert await loop.consider(app, pid, _now()) == "fixes"
    await _spend(app, oid, "5.00")  # a quarter of the cap, mid-run
    gate.set()
    await _idle()
    (row,) = await _improvements(app, pid)
    assert row.status == "review"  # the running improvement finished
    async with app.state.sessionmaker() as s:
        (await s.get(Improvement, row.id)).status = "discarded"
        auto = await s.get(AgentAutonomy, pid)
        auto.auto_started = 0  # even with today's slot free, nothing new starts
        await s.commit()
    assert await loop.consider(app, pid, _now()) is None
    assert len(await _improvements(app, pid)) == 1

    # an AI employee's shadow pauses for the day and goes on the next
    monkeypatch.setattr(shadow, "in_use", lambda app: True)
    c, eoid, employee, body = await _employee_setup(app, monkeypatch)
    epid = employee.project_id
    await _approve(c, epid, body)
    _candidate_model(monkeypatch)
    monkeypatch.setattr(shadow, "score_reply", Scores(live=4, candidate=[4]))
    for _ in range(2):
        await _finished(app, employee, 1)
    async with app.state.sessionmaker() as s:
        (await s.get(User, eoid)).daily_cap_usd = Decimal("20.00")
        await s.commit()
    await _spend(app, eoid, "5.00")
    await watch.advance(app, epid, _now())
    w = await _shadow_watch(app, epid)
    assert w.stage == "shadow" and not (w.state or {}).get("shadow")
    await watch.advance(app, epid, _now() + timedelta(days=1))
    w = await _shadow_watch(app, epid)
    assert len(w.state["shadow"]) == 2
    await c.aclose()


async def test_failed_automatic_improvement_waits_for_tomorrow(app, monkeypatch):
    oid, pid, _v2, fr = await _agent(app, monkeypatch, live=ALL_PASS)
    await _fixes(app, pid, oid, fr, "abc")

    # a refused start spends nothing
    async def refused(app_, project_id, trigger):
        raise improve_start.Refused("No.")

    real = improve_start.start
    monkeypatch.setattr(improve_start, "start", refused)
    assert await loop.consider(app, pid, _now()) is None
    auto = await _autonomy(app, pid)
    assert auto is None or auto.auto_started == 0
    monkeypatch.setattr(improve_start, "start", real)

    # every test passes: the improvement fails, and the day's slot is spent
    assert await loop.consider(app, pid, _now()) == "fixes"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert (row.status, row.error) == ("failed", improve_run.NOTHING_TO_IMPROVE)
    assert await loop.consider(app, pid, _now()) is None
    assert len(await _improvements(app, pid)) == 1
    assert await loop.consider(app, pid, _now() + timedelta(days=1)) == "fixes"
    await _idle()
    assert len(await _improvements(app, pid)) == 2


async def test_paused_or_off_or_account_paused_starts_nothing(app, monkeypatch):
    oid, pid, _v2, fr = await _agent(app, monkeypatch)
    await _fixes(app, pid, oid, fr, "abc")

    async def set_(**fields) -> None:
        async with app.state.sessionmaker() as s:
            row = await autonomy_store.ensure_row(s, pid, oid)
            for k, v in fields.items():
                setattr(row, k, v)
            await s.commit()

    await set_(mode="off")
    assert await loop.consider(app, pid, _now()) is None
    await set_(mode="earned", paused_after_rollbacks=True)
    assert await loop.consider(app, pid, _now()) is None
    await set_(paused_after_rollbacks=False)
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).self_improvement_paused = True
        await s.commit()
    assert await loop.consider(app, pid, _now()) is None
    # without DBOS, nothing either
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).self_improvement_paused = False
        await s.commit()
    monkeypatch.setattr(loop, "in_use", lambda app: False)
    assert await loop.consider(app, pid, _now()) is None
    assert await _improvements(app, pid) == []


async def test_the_watcher_tick_considers_after_advancing(app, monkeypatch):
    from zerolag.autonomy import watcher

    order: list[str] = []

    async def advance(app_, pid, now):
        order.append("advance")

    async def consider(app_, pid, now):
        order.append("consider")

    async def collect(app_, pid, now):
        return 0

    monkeypatch.setattr(watcher, "advance", advance)
    monkeypatch.setattr(loop, "consider", consider)
    monkeypatch.setattr(watcher.collect, "collect", collect)
    await watcher.watch_project(app, "prj_x", _now())
    assert order == ["advance", "consider"]
    order.clear()
    await watcher.watch_project(app, "prj_x", _now(), watched=False)
    assert order == []


async def test_an_agents_first_version_gives_it_an_autonomy_row(app, monkeypatch):
    """The loop only sees agents with a row; pool generation (which may be off) isn't the only
    maker of one."""
    from test_employees import _employee
    from test_generate_build import _login
    from test_runtime_deploy import ready_project

    from zerolag.generate.models import Build
    from zerolag.versions import store as versions_store

    c, oid = await _login(app)
    await c.aclose()
    pid, build_id = await ready_project(app, oid)  # a chat agent
    async with app.state.sessionmaker() as s:
        assert await s.get(AgentAutonomy, pid) is None
        await versions_store.add_version(
            s, await s.get(Build, build_id), "plan", app.state.settings
        )
        await s.commit()
    row = await _autonomy(app, pid)
    assert (row.mode, row.standing) == ("earned", "suggest")
    # an owner's choice stands
    async with app.state.sessionmaker() as s:
        (await s.get(AgentAutonomy, pid)).mode = "off"
        second = Build(project_id=pid, owner_id=oid, prd_version=1, status="ready")
        s.add(second)
        await s.flush()
        await versions_store.add_version(s, second, "plan", app.state.settings)
        await s.commit()
    assert (await _autonomy(app, pid)).mode == "off"

    employee = await _employee(app, oid)
    assert (await _autonomy(app, employee.project_id)).standing == "suggest"
