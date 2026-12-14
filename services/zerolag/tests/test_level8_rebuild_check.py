"""Level 8 plan 2: an owner's rebuild is checked against the saved tests, as a warning."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_generate_build import _login, _project
from test_level8_pool_generation import _case

from zerolag.assistant.runtime import unseal
from zerolag.builder.models import Project
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build, BuildFile
from zerolag.versions import rebuild_check, runs
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

FILES = {"prompt.md": "You help with refunds.", "agent.yaml": "template: chat\n"}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _ready_build(app, pid: str, oid: str) -> str:
    """A ready build of plan version 1 with files, recorded through `build._finish`."""
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=oid, prd_version=1, status="building")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in FILES.items())
        await s.commit()
        bid = b.id
    await build_mod._finish(app, pid, bid, None, "ready", None)
    return bid


async def _agent(app, cases: int = 2):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    await _ready_build(app, pid, oid)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        for i in range(cases):
            await versions_store.add_saved_case(
                s, app.state.settings, project, oid, "owner", _case(i), "Added."
            )
        await s.commit()
    return c, oid, pid


async def _version(app, pid: str, number: int) -> AgentVersion:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(AgentVersion).where(
                AgentVersion.project_id == pid, AgentVersion.number == number
            )
        )


class FakeRuns:
    """Stands in for `run_saved`: per build id, pass/fail by case index (in saved order), with
    a score, cost and time per side."""

    def __init__(self, by_build: dict[str, list[bool]], score=None, cost=None, seconds=None):
        self.by_build = by_build
        self.score, self.cost, self.seconds = score or {}, cost or {}, seconds or {}
        self.calls: list[str | None] = []

    async def __call__(self, app, project_id, owner_id, build_id, case_ids=None, rules=None):
        self.calls.append(build_id)
        async with app.state.sessionmaker() as s:
            rows = await versions_store_rows(s, project_id)
        out = []
        for i, (row, ok) in enumerate(zip(rows, self.by_build[build_id], strict=True)):
            out.append(
                {
                    "index": i,
                    "caseId": row.id,
                    "input": f"request {i}",
                    "passed": ok,
                    "flaky": False,
                    "failures": [] if ok else ["Judge: rubric"],
                    "pool": row.pool,
                    "score": self.score.get(build_id, 4),
                    "cost_usd": self.cost.get(build_id, 0.01),
                    "seconds": self.seconds.get(build_id, 2.0),
                }
            )
        return out


async def versions_store_rows(s, pid):
    from zerolag.versions import cases as saved

    return await saved.list_rows(s, pid)


async def _rebuilt(app, monkeypatch, base: list[bool], new: list[bool], **measures):
    c, oid, pid = await _agent(app, cases=len(base))
    v1 = await _version(app, pid, 1)
    await _ready_build(app, pid, oid)
    v2 = await _version(app, pid, 2)
    fake = FakeRuns({v1.build_id: base, v2.build_id: new}, **measures)
    monkeypatch.setattr(rebuild_check, "run_saved", fake)
    return c, pid, fake


def _sealed(app, version: AgentVersion) -> dict:
    return unseal(version.check_ciphertext, app.state.settings)


async def test_rebuild_marks_a_check_pending(app):
    c, oid, pid = await _agent(app)
    v1 = await _version(app, pid, 1)
    assert (v1.check_status, v1.check_base) == ("none", None)  # a first build
    await _ready_build(app, pid, oid)
    v2 = await _version(app, pid, 2)
    assert (v2.check_status, v2.check_base) == ("pending", 1)
    await c.aclose()


async def test_rebuild_without_saved_cases_is_not_checked(app):
    c, oid, pid = await _agent(app, cases=0)
    await _ready_build(app, pid, oid)
    assert (await _version(app, pid, 2)).check_status == "none"
    await c.aclose()


async def test_template_rebuild_is_not_checked(app):
    c, oid, pid = await _agent(app)
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=oid, prd_version=1, status="building")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in FILES.items())
        await s.commit()
        bid = b.id
    await build_mod._finish(app, pid, bid, None, "ready", None, True)
    assert (await _version(app, pid, 2)).check_status == "none"
    await c.aclose()


async def test_check_reports_regression_as_warning(app, monkeypatch):
    c, pid, fake = await _rebuilt(app, monkeypatch, [True, False], [False, False])
    await rebuild_check.run_check(app, pid, 2)
    v2 = await _version(app, pid, 2)
    assert v2.check_status == "done"
    got = _sealed(app, v2)
    assert got["warnings"] == ["regression"]
    assert got["scorecard"]["pools"]["learn"]["broken"] == 1
    v1 = await _version(app, pid, 1)
    assert fake.calls == [v1.build_id, v2.build_id]
    assert not runs.busy(pid)
    await c.aclose()


async def test_check_reports_core_quality_and_cost(app, monkeypatch):
    c, pid, _fake = await _rebuilt(
        app, monkeypatch, [True, True], [True, True], score={}, cost={}, seconds={}
    )
    async with app.state.sessionmaker() as s:
        rows = await versions_store_rows(s, pid)
        rows[0].pool = "core"
        await s.commit()
    v1, v2 = await _version(app, pid, 1), await _version(app, pid, 2)
    fake = FakeRuns(
        {v1.build_id: [True, True], v2.build_id: [False, True]},
        score={v1.build_id: 4, v2.build_id: 3},
        cost={v1.build_id: 0.01, v2.build_id: 0.02},
    )
    monkeypatch.setattr(rebuild_check, "run_saved", fake)
    await rebuild_check.run_check(app, pid, 2)
    got = _sealed(app, await _version(app, pid, 2))
    assert got["warnings"] == ["core", "quality", "cost_time"]
    await c.aclose()


async def test_check_never_reports_gain_reach_size_or_clean(app, monkeypatch):
    # nothing fixed (the gate's `gain` fails), base fails a case the rebuild fails too
    c, pid, _fake = await _rebuilt(app, monkeypatch, [True, False], [True, False])
    await rebuild_check.run_check(app, pid, 2)
    v2 = await _version(app, pid, 2)
    got = _sealed(app, v2)
    assert v2.check_status == "done" and got["warnings"] == []
    assert "gain" in got["scorecard"]["failed"]
    for rule in ("gain", "reach", "size", "clean", "anchors", "core_live"):
        assert rule not in got["warnings"]
    await c.aclose()


async def test_check_failure_is_failed_without_detail(app, monkeypatch):
    c, pid, _fake = await _rebuilt(app, monkeypatch, [True], [True])

    async def broken(*_a, **_k):
        raise RuntimeError("secret detail http://internal")

    monkeypatch.setattr(rebuild_check, "run_saved", broken)
    await rebuild_check.run_check(app, pid, 2)
    v2 = await _version(app, pid, 2)
    assert (v2.check_status, v2.check_ciphertext) == ("failed", None)
    assert not runs.busy(pid)
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert body["versions"][0]["check"] == {"status": "failed", "warnings": [], "scorecard": None}
    await c.aclose()


async def test_check_waits_while_the_run_slot_is_busy(app, monkeypatch):
    c, pid, fake = await _rebuilt(app, monkeypatch, [True], [True])
    assert runs.reserve(pid)
    try:
        await rebuild_check.run_check(app, pid, 2)
    finally:
        runs.release(pid)
    assert (await _version(app, pid, 2)).check_status == "pending"
    assert fake.calls == []
    await c.aclose()


async def test_rebuild_starts_the_check_in_the_background(app, monkeypatch):
    app.state.settings = app.state.settings.model_copy(update={"rebuild_check_on_build": True})
    c, oid, pid = await _agent(app, cases=1)
    v1 = await _version(app, pid, 1)
    seen: list[str | None] = []

    async def fake(app_, project_id, owner_id, build_id, case_ids=None, rules=None):
        seen.append(build_id)
        return []

    monkeypatch.setattr(rebuild_check, "run_saved", fake)
    await _ready_build(app, pid, oid)
    await rebuild_check.wait_idle()
    v2 = await _version(app, pid, 2)
    assert seen == [v1.build_id, v2.build_id]
    assert v2.check_status == "done"
    await c.aclose()


async def test_change_json_carries_the_check(app, monkeypatch):
    c, pid, _fake = await _rebuilt(app, monkeypatch, [True, False], [False, False])
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    v2, v1 = body["versions"]
    assert v1["check"] is None
    assert v2["check"] == {"status": "pending", "warnings": [], "scorecard": None}
    await rebuild_check.run_check(app, pid, 2)
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    check = body["versions"][0]["check"]
    assert (check["status"], check["warnings"]) == ("done", ["regression"])
    assert check["scorecard"]["pools"]["learn"]["broken"] == 1
    await c.aclose()


async def test_running_check_goes_back_to_pending_at_startup(app, monkeypatch):
    c, pid, _fake = await _rebuilt(app, monkeypatch, [True], [True])
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 2)
        )
        v2.check_status = "running"
        await s.commit()
    async with app.router.lifespan_context(app):
        assert (await _version(app, pid, 2)).check_status == "pending"
    await c.aclose()


async def test_rebuild_writes_pools_first_then_checks(app, monkeypatch):
    """Both need the agent's one run slot: after a plan rebuild of an agent with no Core
    tests, its tests are written first and the check runs after, so neither is dropped."""
    from test_level8_pool_generation import FakeTeeth, FakeWriter, _fake

    from zerolag.autonomy import pools
    from zerolag.autonomy.models import AgentAutonomy

    app.state.settings = app.state.settings.model_copy(
        update={"rebuild_check_on_build": True, "pools_on_plan": True}
    )
    c, oid, pid = await _agent(app, cases=1)
    await pools.wait_idle()  # v1's own pool writing, if any, is done
    async with app.state.sessionmaker() as s:
        for row in await versions_store_rows(s, pid):
            if row.pool != "learn":
                await s.delete(row)
        auto = await s.get(AgentAutonomy, pid)
        if auto is not None:
            auto.pools_status, auto.pools_error = "none", None
        await s.commit()
    _fake(monkeypatch, FakeWriter(), FakeTeeth())
    order: list[str] = []
    generate = pools.generate_pools

    async def spy_generate(*a, **k):
        order.append("pools")
        await generate(*a, **k)

    async def fake_runs(app_, project_id, owner_id, build_id, case_ids=None, rules=None):
        order.append("check")
        return []

    monkeypatch.setattr(pools, "generate_pools", spy_generate)
    monkeypatch.setattr(rebuild_check, "run_saved", fake_runs)
    await _ready_build(app, pid, oid)
    await rebuild_check.wait_idle()
    await pools.wait_idle()
    async with app.state.sessionmaker() as s:
        auto = await s.get(AgentAutonomy, pid)
        assert (auto.pools_status, auto.pools_error) == ("ready", None)
    assert (await _version(app, pid, 2)).check_status == "done"
    assert order == ["pools", "check", "check"]
    assert not runs.busy(pid)
    await c.aclose()


# --- plan 3 carry-overs -----------------------------------------------------------------------


async def test_new_rebuild_check_clears_older_pending_ones(app):
    c, oid, pid = await _agent(app)
    await _ready_build(app, pid, oid)
    assert (await _version(app, pid, 2)).check_status == "pending"
    await _ready_build(app, pid, oid)
    v2, v3 = await _version(app, pid, 2), await _version(app, pid, 3)
    assert v2.check_status == "none"  # it would only ever check a version the owner moved off
    assert (v3.check_status, v3.check_base) == ("pending", 2)
    await c.aclose()


async def test_pool_writing_inside_a_check_is_stopped_at_shutdown(app, monkeypatch):
    import asyncio

    from zerolag.autonomy import pools
    from zerolag.autonomy.models import AgentAutonomy

    c, oid, pid = await _agent(app, cases=1)
    await pools.wait_idle()
    app.state.settings = app.state.settings.model_copy(update={"pools_on_plan": True})
    async with app.state.sessionmaker() as s:
        for row in await versions_store_rows(s, pid):
            if row.pool != "learn":
                await s.delete(row)
        await s.commit()
    started = asyncio.Event()

    async def slow(app_, project_id, owner_id):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(pools, "_generate", slow)
    rebuild_check.start(app, pid, 1, owner_id=oid)
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert pools.generating(pid) and runs.busy(pid)
        await pools.stop_all()  # the shutdown stops pool writing first, wherever it runs
        assert not pools.generating(pid)
        assert not runs.busy(pid)
        async with app.state.sessionmaker() as s:
            auto = await s.get(AgentAutonomy, pid)
            assert (auto.pools_status, auto.pools_error) == ("failed", pools.INTERRUPTED)
    finally:
        await rebuild_check.stop_all()
    await c.aclose()


async def test_running_check_answers_run_and_improve_plainly(app, monkeypatch):
    """Without DBOS the owner can still press Run or Improve while a rebuild check holds the
    run slot: they hear what is going on."""
    from zerolag.generate import templates

    c, pid, _fake = await _rebuilt(app, monkeypatch, [True], [True])
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 2)
        )
        v2.check_status = "running"
        stamp = await s.scalar(
            select(BuildFile).where(
                BuildFile.build_id == v2.build_id, BuildFile.path == "agent.yaml"
            )
        )
        stamp.content = f"template: chat@{templates.template_version('chat')}\n"
        await s.commit()
    assert runs.reserve(pid)
    want = "Zerolag is checking v2 against your saved tests. Try again in a few minutes."
    try:
        r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 2})
        assert (r.status_code, r.json()["detail"]) == (409, want)
        r = await c.post(f"/api/projects/{pid}/improvements", json={})
        assert (r.status_code, r.json()["detail"]) == (409, want)
    finally:
        runs.release(pid)
    # any other run holding the slot keeps the usual sentence
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 2)
        )
        v2.check_status = "done"
        await s.commit()
    assert runs.reserve(pid)
    try:
        r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 2})
        assert (r.status_code, r.json()["detail"]) == (409, runs.BUSY)
    finally:
        runs.release(pid)
    await c.aclose()
