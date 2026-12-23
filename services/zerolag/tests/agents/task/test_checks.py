"""Build checks of task agents, inside Zerolag: the build's cases run as tasks of its own native
task app, in a fresh `check` scope of its project, on Zerolag's DBOS (no subprocess, no relay).
The model and tool calls go through Zerolag's own gateways with the check's `preview` token
(long-running, the plan's tool-call limit). A kill case restarts the task from its checkpoint
(`durable.restart_task`) and checks that no finished work ran again; the scope's tasks are
cancelled and its rows removed when the run ends.
"""

import asyncio
import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from task_build_support import Script, cases, task_package
from test_generate_runner import _owner

from agents.task.conftest import make_project
from zerolag.agents.models import NativeTask
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import durable
from zerolag.generate import runner as runner_mod
from zerolag.generate.runner import (
    NO_PROJECT_MESSAGE,
    NO_RESTART_MESSAGE,
    REDID_MESSAGE,
    TIMEOUT_MESSAGE,
    CapReached,
    CaseResult,
    StartFailed,
    ToolCall,
    redid,
    run_task_cases,
)
from zerolag.proxy.tokens import ModelToken
from zerolag.tools.models import ToolEvent


@pytest.fixture(autouse=True)
def no_subprocess(monkeypatch):
    """A task check never starts a process."""

    async def refuse(*args, **kwargs):
        raise AssertionError("a task build check started a process")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)


async def _check_tasks(app, pid: str) -> list[NativeTask]:
    async with app.state.sessionmaker() as s:
        q = select(NativeTask).where(NativeTask.project_id == pid, NativeTask.env == "check")
        return list((await s.scalars(q)).all())


async def _tool_events(app, owner: str) -> list[ToolEvent]:
    async with app.state.sessionmaker() as s:
        q = select(ToolEvent).where(ToolEvent.owner_id == owner).order_by(ToolEvent.created_at)
        return list((await s.scalars(q)).all())


async def _run(app, owner, pid, files, task_cases, **kw) -> list[CaseResult]:
    return await run_task_cases(
        app, owner, files, task_cases, lambda r: None, project_id=pid, tools=["calculator"], **kw
    )


async def test_task_build_check_runs_native(running, upstream_mock):
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    script = Script(upstream_mock)
    files, task_cases = task_package(cases())
    task_cases = [task_cases[0].model_copy(update={"kill_after_events": None})]
    started: list[str] = []
    during: dict[str, object] = {}

    async def on_case(result: CaseResult) -> None:
        during["tasks"] = await _check_tasks(app, pid)
        during["checks"] = dict(app.state.native_checks)

    [result] = await run_task_cases(
        app,
        owner,
        files,
        task_cases,
        on_case,
        on_started=lambda: started.append("up"),
        project_id=pid,
        tools=["calculator"],
    )
    assert result.passed and not result.flaky, result
    assert result.input == "Work out 6*7 and 1+1"
    assert started == ["up"]
    assert script.calls == 3
    # the case ran as a task of the check scope, served by the router for the run
    [task] = during["tasks"]
    assert task.status == "succeeded" and task.session
    assert list(during["checks"]) == [AgentScope(pid, "check", task.session).name()]
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.purpose == "preview"
    assert token.long_running is True
    assert token.max_tool_calls == 40  # the plan's limit
    assert token.tools == ["calculator"]
    assert token.revoked_at is not None
    assert token.agent_id is not None  # the test spend counts toward the build's project
    assert [e.tool for e in await _tool_events(app, owner)] == ["calculator", "calculator"]


async def test_kill_case_restarts_from_checkpoint(running, upstream_mock, monkeypatch):
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    # Events: 1 running, 2 the first tool call. The restart lands while the second model
    # call is held back; the task resumes from its checkpoint, no finished step again.
    script = Script(upstream_mock, delay_second_s=2.0)
    files, task_cases = task_package(cases())
    restarts: list[str] = []
    real = durable.restart_task

    async def spy(app_, task_id):
        restarts.append(task_id)
        return await real(app_, task_id)

    monkeypatch.setattr(durable, "restart_task", spy)
    compared: list[tuple] = []
    real_redid = runner_mod.redid

    def redid_spy(before, after, run_id):
        compared.append((list(before), list(after), run_id))
        return real_redid(before, after, run_id)

    monkeypatch.setattr(runner_mod, "redid", redid_spy)
    [result] = await _run(app, owner, pid, files, task_cases)
    assert result.passed and not result.flaky, result
    assert len(restarts) == 1
    # the check saw its own tool calls: 6*7 answered before the restart, 1+1 after it
    [(before, after, run_id)] = compared
    assert run_id == restarts[0]
    assert [(c.name, json.loads(c.body), c.status, c.run_id) for c in before] == [
        ("calculator", {"expression": "6*7"}, 200, run_id)
    ]
    assert [json.loads(c.body)["expression"] for c in after] == ["1+1"]
    # the finished tool call never ran again: one 6*7 and one 1+1 in all
    assert [e.tool for e in await _tool_events(app, owner)] == ["calculator", "calculator"]
    assert script.calls == 3


async def test_kill_case_whose_restart_fails_fails_plainly(running, upstream_mock, monkeypatch):
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    Script(upstream_mock, delay_second_s=2.0)
    files, task_cases = task_package(cases())

    async def broken(*args, **kwargs):
        raise RuntimeError("DBOS refused the fork")

    monkeypatch.setattr(durable, "RESTART_RETRY_S", ())
    monkeypatch.setattr(durable, "_cancel_and_fork", broken)
    restarts: list[str] = []
    real = durable.restart_task

    async def spy(app_, task_id):
        restarts.append(task_id)
        return await real(app_, task_id)

    monkeypatch.setattr(durable, "restart_task", spy)
    [result] = await _run(app, owner, pid, files, task_cases)
    assert not result.passed and not result.flaky
    assert result.failures == [NO_RESTART_MESSAGE]
    assert len(restarts) == 1  # not rerun like flakiness
    assert NO_RESTART_MESSAGE == "The agent didn't come back after a restart."


async def test_a_restart_that_never_lands_fails_after_the_wait(running, upstream_mock, monkeypatch):
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    Script(upstream_mock, delay_second_s=2.0)
    files, task_cases = task_package(cases())

    async def never(app_, task_id):
        return True  # "under way", and nothing happens

    monkeypatch.setattr(durable, "restart_task", never)
    monkeypatch.setattr(runner_mod, "RESTART_WAIT_S", 0.5)
    [result] = await _run(app, owner, pid, files, task_cases)
    assert result.failures == [NO_RESTART_MESSAGE]


async def test_cancel_case(running, upstream_mock):
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    Script(upstream_mock, delay_second_s=2.0)
    cancel = (
        "- example: 1\n"
        '  task: {input: "Work out 6*7 and 1+1, slowly"}\n'
        "  expect: cancelled\n"
        "  cancel_after_events: 2\n"
    )
    files, task_cases = task_package(cases(cancel))
    [result] = await _run(app, owner, pid, files, task_cases[1:])
    assert result.passed and not result.flaky, result


async def test_cap_reached_mid_case(running, upstream_mock):
    app = running
    owner = await _owner(app, cap=Decimal(0))
    pid, _ = await make_project(app, owner)
    script = Script(upstream_mock)
    files, task_cases = task_package(cases())
    with pytest.raises(CapReached) as exc:
        await _run(app, owner, pid, files, task_cases)
    assert str(exc.value).startswith(
        "You've reached your daily spending limit of $0.00. It renews at 00:00 UTC on "
    )
    assert script.calls == 0  # the gateway refused before upstream
    assert await _check_tasks(app, pid) == []


async def test_check_task_rows_removed(running, upstream_mock, monkeypatch):
    """A case that times out leaves its task running: the run's end cancels its workflow and
    removes the scope's rows, its secrets, its config and its router entry."""
    app = running
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    Script(upstream_mock, delay_second_s=30.0)
    monkeypatch.setattr(runner_mod, "CASE_TIMEOUT_S", 1.0)
    files, task_cases = task_package(cases())
    task_cases = [task_cases[0].model_copy(update={"kill_after_events": None})]
    seen: list[NativeTask] = []
    real = runner_mod._TaskRun._attempt

    async def attempt(self, case, out_id):
        try:
            return await real(self, case, out_id)
        finally:
            seen.extend(await _check_tasks(app, pid))

    monkeypatch.setattr(runner_mod._TaskRun, "_attempt", attempt)
    [result] = await _run(app, owner, pid, files, task_cases)
    assert result.failures == [TIMEOUT_MESSAGE]
    assert seen  # the task was there while the case ran
    assert await _check_tasks(app, pid) == []
    assert app.state.native_checks == {}
    assert app.state.__dict__.get("native_task_checks", {}) == {}
    from dbos import DBOS

    for wid in {t.workflow_id for t in seen if t.workflow_id}:
        status = await DBOS.get_workflow_status_async(wid)
        assert status is None or status.status not in durable.WAITING


async def test_a_check_needs_its_project(running):
    owner = await _owner(running)
    files, task_cases = task_package(cases())
    with pytest.raises(StartFailed) as exc:
        await _run(running, owner, None, files, task_cases)
    assert str(exc.value) == NO_PROJECT_MESSAGE


async def test_a_check_without_dbos_fails_to_start(app):
    owner = await _owner(app)
    pid, _ = await make_project(app, owner)
    files, task_cases = task_package(cases())
    with pytest.raises(StartFailed) as exc:
        await _run(app, owner, pid, files, task_cases)
    assert str(exc.value) == runner_mod.NO_TASK_RUNTIME_MESSAGE
    async with app.state.sessionmaker() as s:
        tokens = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
        assert all(t.revoked_at is not None for t in tokens)
        assert await s.scalar(select(func.count()).select_from(NativeTask)) == 0


def test_redid_counts_finished_calls_run_again_after_the_kill():
    def call(expr: str, status: int | None = 200, run: str = "t1") -> ToolCall:
        return ToolCall(run, "web_search", json.dumps({"query": expr}).encode(), status)

    # the same search three times is the agent's own business (no kill, or all before it)
    assert not redid([], [call("q")] * 3, "t1")
    assert not redid([call("q")] * 3, [], "t1")
    # one rerun of a finished call is allowed (it may have been in flight at the kill)
    assert not redid([call("q")], [call("q")], "t1")
    # a call finished before the kill, run twice after it: finished work redone
    assert redid([call("q")], [call("q"), call("q")], "t1")
    # refused or unanswered before the kill: retrying it is not redoing work
    assert not redid([call("q", 429)], [call("q"), call("q")], "t1")
    assert not redid([call("q", None)], [call("q"), call("q")], "t1")
    # other tasks and other inputs don't count
    assert not redid([call("q")], [call("q", run="t2")] * 2, "t1")
    assert not redid([call("q")], [call("r"), call("r")], "t1")
    assert REDID_MESSAGE == "The agent redid finished work after a restart."
