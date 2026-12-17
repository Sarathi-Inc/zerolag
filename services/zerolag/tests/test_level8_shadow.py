"""Level 8 plan 2, Task 6: AI employees try a new version alongside (shadow), then on a few jobs
(canary), before it's theirs."""

import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from test_case_runs import Judge
from test_employee_feedback import APP_INPUT, _job
from test_employee_improve import (
    GOOD,
    GOOD_RULES,
    INPUTS,
    FakeReplays,
    _improve,
    _item,
    _key,  # noqa: F401  (fixture)
    _no_deploy,  # noqa: F401  (fixture)
)
from test_employee_replay import Scripted, text, use
from test_employees import _employee, _plan
from test_generate_build import _login

from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.assistant.models import AssistantJob
from zerolag.autonomy import shadow, store, watch
from zerolag.autonomy.models import AgentAutonomy, DeployEvent, Notice, ReleaseWatch
from zerolag.connections.models import Approval
from zerolag.employees import replay
from zerolag.employees import spec as employee_spec
from zerolag.feedback.models import FeedbackItem
from zerolag.improve import run as improve_run
from zerolag.tools import routes as tool_routes
from zerolag.versions import revert
from zerolag.versions import store as versions_store

LIVE_ANSWER = "You have two unread emails: an invoice and a newsletter."


@pytest.fixture(autouse=True)
def _watcher_on(monkeypatch):
    """Shadow and canary need the watcher (DBOS); tests drive it by hand."""
    monkeypatch.setattr(shadow, "in_use", lambda app: True)


class Scores:
    """Stands in for the scorer: the live answer gets `live`, the candidate's the next of
    `candidate` (the last one repeats)."""

    def __init__(self, live: int = 4, candidate: list[int] | None = None):
        self.live, self.candidate = live, list(candidate or [4])
        self.calls: list[str] = []

    async def __call__(self, app, owner_id, job, case_input, output, rubric=None, project_id=None):
        self.calls.append(output)
        if output == LIVE_ANSWER:
            return self.live
        return self.candidate.pop(0) if len(self.candidate) > 1 else self.candidate[0]


async def _setup(app, monkeypatch, plan: dict | None = None, items: list | None = None):
    """An employee with two saved cases and an improvement waiting for review. A feedback item
    on the failing case goes into `items` when given (the improvement carries it)."""
    fake = FakeReplays({"a": True, "b": False}, {"a": True, "b": True})
    c, oid = await _login(app)
    employee = await _employee(app, oid, plan)
    pid = employee.project_id
    for letter, input_text in INPUTS.items():
        case = {"input": input_text, "checks": [{"kind": "contains", "value": "x"}]}
        r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
        assert r.status_code == 201, r.text
        fake.ids[letter] = r.json()["id"]
    if items is not None:
        items.append(await _item(app, pid, oid, fake.ids["b"]))

    async def no_build(*_a, **_k):
        raise AssertionError("an AI employee has no candidate build")

    app.state.assistant_model_caller = Judge(GOOD)
    monkeypatch.setattr(improve_run, "run_saved", fake)
    monkeypatch.setattr(improve_run, "build_candidate", no_build)
    body = await _improve(c, pid)
    assert body["status"] == "review", body
    return c, oid, employee, body


async def _approve(c, pid, body) -> dict:
    r = await c.post(f"/api/projects/{pid}/improvements/{body['id']}/approve", json={})
    assert r.status_code == 200, r.text
    return r.json()


async def _watch(app, pid) -> ReleaseWatch:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(ReleaseWatch)
            .where(ReleaseWatch.project_id == pid)
            .order_by(ReleaseWatch.started_at.desc())
        )


async def _current(app, pid) -> int:
    async with app.state.sessionmaker() as s:
        return (await versions_store.current_version(s, pid)).number


async def _finished(app, employee, version: int, status: str = "done", after=None) -> str:
    """A job of the employee that ran `version` and has ended."""
    job_id = await _job(app, employee, status=status, answer=LIVE_ANSWER)
    async with app.state.sessionmaker() as s:
        job = await s.get(AssistantJob, job_id)
        job.version_number = version
        if after is not None:
            job.created_at = after
        job.ended_at = max(datetime.now(UTC), job.created_at) + timedelta(seconds=1)
        await s.commit()
    return job_id


def _candidate_model(
    monkeypatch, answer: str = "Two unread: an invoice, a newsletter."
) -> Scripted:
    model = Scripted([[text(answer)]] * 10)
    monkeypatch.setattr(replay, "model_caller", lambda app_, plaintext: model)
    return model


async def _notices(app, pid) -> list[str]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(Notice.kind).where(Notice.project_id == pid)))


# --- approve ----------------------------------------------------------------------------------


async def test_employee_with_apps_shadows_first(app, monkeypatch):
    c, _oid, employee, body = await _setup(app, monkeypatch)
    pid = employee.project_id
    out = await _approve(c, pid, body)
    assert out["notice"] == "v2 will try the next 3 jobs alongside v1 first."
    assert out["current"] == 1  # its jobs keep using v1
    w = await _watch(app, pid)
    assert (w.stage, w.kind, w.version_number, w.previous_number) == ("shadow", "rules", 2, 1)
    assert w.improvement_id == body["id"]
    async with app.state.sessionmaker() as s:
        events = list(
            await s.scalars(select(DeployEvent.version_number).where(DeployEvent.project_id == pid))
        )
    assert events == [1]
    await c.aclose()


async def test_employee_without_apps_goes_to_canary(app, monkeypatch):
    plan = _plan(apps=[], routines=[])
    c, _oid, employee, body = await _setup(app, monkeypatch, plan)
    pid = employee.project_id
    out = await _approve(c, pid, body)
    assert out["notice"] == "v2 takes the next 5 jobs; Zerolag watches them."
    assert out["current"] == 2
    w = await _watch(app, pid)
    assert (w.stage, w.version_number, w.previous_number) == ("canary", 2, 1)
    async with app.state.sessionmaker() as s:
        last = await s.scalar(
            select(DeployEvent).where(DeployEvent.project_id == pid).order_by(DeployEvent.at.desc())
        )
    assert last.version_number == 2 and last.at == w.started_at
    await c.aclose()


async def test_approve_without_the_watcher_is_as_before(app, monkeypatch):
    monkeypatch.setattr(shadow, "in_use", lambda app: False)
    c, _oid, employee, body = await _setup(app, monkeypatch)
    out = await _approve(c, employee.project_id, body)
    assert out["current"] == 2 and out["notice"] is None
    assert await _watch(app, employee.project_id) is None
    await c.aclose()


# --- shadow -----------------------------------------------------------------------------------


async def test_shadow_passes_after_three_jobs_not_worse(app, monkeypatch):
    c, _oid, employee, body = await _setup(app, monkeypatch)
    pid = employee.project_id
    await _approve(c, pid, body)
    model = _candidate_model(monkeypatch)
    scores = Scores(live=4, candidate=[4])
    monkeypatch.setattr(shadow, "score_reply", scores)
    for _ in range(2):
        await _finished(app, employee, 1)
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert w.stage == "shadow" and len(w.state["shadow"]) == 2
    assert await _current(app, pid) == 1
    # the candidate saw the new rules
    assert GOOD_RULES in model.seen[0]["system"]
    await _finished(app, employee, 1)
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert w.stage == "canary"
    assert [set(e) for e in w.state["shadow"]] == [{"jobId", "live", "candidate"}] * 3
    assert await _current(app, pid) == 2
    async with app.state.sessionmaker() as s:
        events = list(
            await s.scalars(
                select(DeployEvent.version_number)
                .where(DeployEvent.project_id == pid)
                .order_by(DeployEvent.at)
            )
        )
    assert events == [1, 2]
    await c.aclose()


async def test_shadow_worse_once_after_rescore_fails(app, monkeypatch):
    items: list[str] = []
    c, oid, employee, body = await _setup(app, monkeypatch, items=items)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, oid)
        row.standing, row.clean_releases = "automatic", 3
        await s.commit()
    await _approve(c, pid, body)
    _candidate_model(monkeypatch)
    scores = Scores(live=4, candidate=[2, 3])  # lower, and still lower when scored again
    monkeypatch.setattr(shadow, "score_reply", scores)
    await _finished(app, employee, 1)
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert (w.stage, w.outcome) == ("closed", "shadow_failed")
    assert len(scores.calls) == 4  # scored once more, both answers
    assert w.state["shadow"][0]["candidate"] == 3
    assert await _current(app, pid) == 1  # the candidate stays unused
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
    assert (row.standing, row.clean_releases) == ("suggest", 0)
    assert await _notices(app, pid) == ["shadow_failed"]
    # v2 never served: the feedback it carried isn't shown as fixed
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, items[0])
    assert (item.status, item.version_number) == ("reverted", 2)

    # a lower score that isn't lower when scored again passes
    c2, _oid2, employee2, body2 = await _setup(app, monkeypatch)
    pid2 = employee2.project_id
    await _approve(c2, pid2, body2)
    monkeypatch.setattr(shadow, "score_reply", Scores(live=4, candidate=[3, 4]))
    await _finished(app, employee2, 1)
    await watch.advance(app, pid2, datetime.now(UTC))
    w = await _watch(app, pid2)
    assert w.stage == "shadow" and w.state["shadow"][0]["candidate"] == 4
    await c.aclose()
    await c2.aclose()


async def test_shadow_never_runs_a_real_tool(app, monkeypatch):
    c, _oid, employee, body = await _setup(app, monkeypatch)
    pid = employee.project_id
    await _approve(c, pid, body)

    async def boom(*a, **kw):
        raise AssertionError("a real tool ran")

    monkeypatch.setattr(jobs.JobContext, "call_tool", boom)
    monkeypatch.setattr(jobs, "call_tool", boom)
    monkeypatch.setattr(tool_routes, "call_tool_inprocess", boom)
    for name in ("share_plan", "progress", "final_answer", "propose_employee"):
        monkeypatch.setattr(brain, name, boom)
    for name, tool in list(employee_spec._EXTRA.items()):
        monkeypatch.setitem(employee_spec._EXTRA, name, dataclasses.replace(tool, run=boom))
    sending = {"app": "gmail", "action": "SEND_EMAIL", "args": {"to": "x@example.com"}}
    model = Scripted(
        [
            [use("app_run", APP_INPUT, 1)],
            [use("app_run", sending, 2)],
            [text("Sent.")],
        ]
    )
    monkeypatch.setattr(replay, "model_caller", lambda app_, plaintext: model)
    monkeypatch.setattr(shadow, "score_reply", Scores(live=4, candidate=[4]))
    await _finished(app, employee, 1)
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert len(w.state["shadow"]) == 1
    # the read got the job's recorded result; the send got the stand-in: nothing ran
    results = [
        b["content"]
        for m in model.seen[-1]["messages"]
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
    ]
    assert "Invoice" in results[0]
    assert "nothing was done" in results[1]
    await c.aclose()


# --- canary -----------------------------------------------------------------------------------


async def _in_canary(app, monkeypatch):
    plan = _plan(apps=[], routines=[])
    c, oid, employee, body = await _setup(app, monkeypatch, plan)
    await _approve(c, employee.project_id, body)
    await c.aclose()
    w = await _watch(app, employee.project_id)
    assert w.stage == "canary"
    return oid, employee, w


async def test_canary_two_bad_jobs_roll_back(app, monkeypatch):
    oid, employee, w = await _in_canary(app, monkeypatch)
    pid = employee.project_id
    after = w.started_at + timedelta(seconds=1)
    await _finished(app, employee, 2, after=after)
    await _finished(app, employee, 2, status="error", after=after + timedelta(seconds=1))
    await watch.advance(app, pid, datetime.now(UTC))
    assert (await _watch(app, pid)).stage == "canary"  # one bad job isn't enough
    declined = await _finished(app, employee, 2, after=after + timedelta(seconds=2))
    async with app.state.sessionmaker() as s:
        job = await s.get(AssistantJob, declined)
        s.add(
            Approval(
                owner_id=oid,
                agent_id=pid,
                status="rejected",
                dedupe_key="d",
                expires_at=job.created_at + timedelta(days=1),
                decided_at=job.created_at + timedelta(milliseconds=10),
            )
        )
        await s.commit()
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert (w.stage, w.outcome) == ("closed", "canary_failed")
    assert await _current(app, pid) == 1
    assert sorted(await _notices(app, pid)) == ["canary_failed"]
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
        last = await s.scalar(
            select(DeployEvent).where(DeployEvent.project_id == pid).order_by(DeployEvent.at.desc())
        )
    assert row.standing == "suggest"
    assert (last.version_number, last.actor, last.rollback) == (1, "agent", True)


async def test_canary_clean_moves_to_watching(app, monkeypatch):
    _oid, employee, w = await _in_canary(app, monkeypatch)
    pid = employee.project_id
    after = w.started_at + timedelta(seconds=1)
    for i in range(4):
        await _finished(app, employee, 2, after=after + timedelta(seconds=i))
    await _finished(app, employee, 2, status="error", after=after + timedelta(seconds=9))
    await _finished(app, employee, 1, after=after)  # an older version's job doesn't count
    await watch.advance(app, pid, datetime.now(UTC))
    w2 = await _watch(app, pid)
    assert w2.stage == "watching"
    assert len(w2.state["canary"]) == 5
    assert w2.started_at == w.started_at  # the window counts from the release
    assert await _current(app, pid) == 2
    # a job still running holds the canary until it ends
    _oid, employee, w = await _in_canary(app, monkeypatch)
    pid = employee.project_id
    await _finished(app, employee, 2, after=w.started_at + timedelta(seconds=1))
    running = await _job(app, employee, status="running")
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AssistantJob)
            .where(AssistantJob.id == running)
            .values(version_number=2, created_at=w.started_at + timedelta(seconds=2))
        )
        await s.commit()
    for i in range(3, 7):
        await _finished(app, employee, 2, after=w.started_at + timedelta(seconds=i))
    await watch.advance(app, pid, datetime.now(UTC))
    assert (await _watch(app, pid)).stage == "canary"
    await asyncio.sleep(0)


async def test_owner_revert_during_the_shadow_replay_stands(app, monkeypatch):
    c, _oid, employee, body = await _setup(app, monkeypatch)
    pid = employee.project_id
    await _approve(c, pid, body)
    _candidate_model(monkeypatch)
    inner = Scores(live=4, candidate=[4])
    moved: list[bool] = []

    async def scores(*args, **kwargs):
        if not moved:  # the owner reverts while the shadow is being scored
            moved.append(True)
            await revert.revert_to(app, pid, 2, "owner", None)
        return await inner(*args, **kwargs)

    monkeypatch.setattr(shadow, "score_reply", scores)
    for _ in range(3):
        await _finished(app, employee, 1)
    await watch.advance(app, pid, datetime.now(UTC))
    first = await _watch_list(app, pid)
    assert [(w.stage, w.outcome) for w in first] == [("closed", "replaced")]
    assert await _current(app, pid) == 2
    async with app.state.sessionmaker() as s:
        events = list(
            await s.scalars(
                select(DeployEvent.actor)
                .where(DeployEvent.project_id == pid)
                .order_by(DeployEvent.at)
            )
        )
    assert events == ["owner", "owner"]  # activation and the owner's revert: nothing pinned after
    await c.aclose()


async def test_owner_revert_onto_a_shadowing_version_is_watched_as_the_owners(app, monkeypatch):
    c, _oid, employee, body = await _setup(app, monkeypatch)
    pid = employee.project_id
    await _approve(c, pid, body)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 2})
    assert r.status_code == 200, r.text
    await watch.advance(app, pid, datetime.now(UTC))
    shadowed, mine = await _watch_list(app, pid)
    assert (shadowed.stage, shadowed.outcome) == ("closed", "replaced")
    assert (mine.version_number, mine.previous_number, mine.stage) == (2, 1, "watching")
    assert mine.kind == "owner"  # never rolled back by itself
    await c.aclose()


async def _watch_list(app, pid) -> list[ReleaseWatch]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(ReleaseWatch)
                .where(ReleaseWatch.project_id == pid)
                .order_by(ReleaseWatch.started_at)
            )
        )


# --- plan 3 carry-overs -----------------------------------------------------------------------


async def _age(app, pid, days: float) -> ReleaseWatch:
    async with app.state.sessionmaker() as s:
        w = await s.scalar(
            select(ReleaseWatch).where(
                ReleaseWatch.project_id == pid, ReleaseWatch.stage != "closed"
            )
        )
        shift = w.started_at - (datetime.now(UTC) - timedelta(days=days))
        w.started_at -= shift
        for e in await s.scalars(select(DeployEvent).where(DeployEvent.project_id == pid)):
            e.at -= shift  # the history moves back with it
        await s.commit()
        return w


async def test_shadow_and_canary_stop_at_7_days(app, monkeypatch):
    items: list[str] = []
    c, oid, employee, body = await _setup(app, monkeypatch, items=items)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, oid)
        row.standing, row.clean_releases = "automatic", 3
        await s.commit()
    await _approve(c, pid, body)
    _candidate_model(monkeypatch)
    monkeypatch.setattr(shadow, "score_reply", Scores(live=4, candidate=[4]))
    await _age(app, pid, 7.01)
    await _finished(app, employee, 1)  # one job tried; it needed 3
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert (w.stage, w.outcome) == ("closed", "not_enough")
    assert await _current(app, pid) == 1  # the previous version stays
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
        item = await s.get(FeedbackItem, items[0])
    assert (row.standing, row.clean_releases) == ("automatic", 3)  # not demoted
    assert (item.status, item.version_number) == ("reverted", 2)  # its feedback is back
    assert await _notices(app, pid) == ["watch_report"]
    await c.aclose()

    # a canary with fewer than 5 jobs after 7 days is watched like any other release
    _oid, employee, w = await _in_canary(app, monkeypatch)
    pid = employee.project_id
    aged = await _age(app, pid, 7.01)
    for i in range(2):
        await _finished(app, employee, 2, after=aged.started_at + timedelta(seconds=i + 1))
    await watch.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert w.stage == "watching" and len(w.state["canary"]) == 2
    assert await _current(app, pid) == 2


async def test_replacing_a_shadow_watch_returns_its_feedback(app, monkeypatch):
    items: list[str] = []
    c, oid, employee, body = await _setup(app, monkeypatch, items=items)
    pid = employee.project_id
    await _approve(c, pid, body)
    assert (await _watch(app, pid)).stage == "shadow"
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, items[0])
        assert (item.status, item.version_number) == ("live", 2)
        # the owner changes the plan meanwhile: a new version its jobs use from now
        v1 = await versions_store.current_version(s, pid)
        v3 = await versions_store.add_employee_version(
            s, pid, oid, v1.prd_version, "", "plan", summary="New plan."
        )
        from zerolag.autonomy import history

        await history.record_live(s, pid, oid, v3.number, None, "owner")
        await s.commit()
    await watch.advance(app, pid, datetime.now(UTC))
    first = (await _watch_list(app, pid))[0]
    assert (first.version_number, first.outcome) == (2, "replaced")
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, items[0])
    assert (item.status, item.version_number) == ("reverted", 2)
    await c.aclose()


async def test_can_ask_counts_as_reach_for_shadow(app, monkeypatch):
    """Level 9: an employee with no apps but a Can ask list reaches outside (its members act
    with their own apps), so a new version shadows first."""
    from test_handoffs_members import _employee as _member

    from zerolag.accounts.models import User
    from zerolag.employees.plan import EmployeePlan
    from zerolag.handoffs import members

    plan = _plan(apps=[], routines=[])
    c, oid, employee, body = await _setup(app, monkeypatch, plan)
    pid = employee.project_id
    parsed = EmployeePlan.model_validate(plan)
    async with app.state.sessionmaker() as s:
        assert not await shadow.reaches_outside(s, parsed, pid)
        helper = await _member(s, await s.get(User, oid), "Helper")
        await members.set_can_ask(s, oid, pid, [helper])
        await s.commit()
        assert await shadow.reaches_outside(s, parsed, pid)
    out = await _approve(c, pid, body)
    assert out["notice"] == "v2 will try the next 3 jobs alongside v1 first."
    assert (await _watch(app, pid)).stage == "shadow"
    await c.aclose()
