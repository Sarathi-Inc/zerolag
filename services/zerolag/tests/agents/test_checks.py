"""Build checks and saved tests of chat and io agents run inside Zerolag: the build's cases go
to its own native agent app in a `check` scope (registered in the router for the run), never
to an imported package; the scope's rows go when the run ends. Task agents' checks run inside
Zerolag too, as tasks (tests/agents/task/test_checks.py)."""

import uuid

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select
from test_generate_runner import Upstream, _owner, package

from zerolag.agents.models import NativeRun
from zerolag.agents.scope import parse
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.models import Project
from zerolag.generate import runner as runner_mod
from zerolag.generate.runner import CaseResult, run_cases
from zerolag.versions import runs
from zerolag.versions.models import CaseRun


async def _project(app, owner: str) -> str:
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="Bot", prompt="x")
        s.add(p)
        await s.commit()
        return p.id


async def _check_rows(app, pid: str) -> int:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(func.count())
            .select_from(NativeRun)
            .where(NativeRun.project_id == pid, NativeRun.env == "check")
        )


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture
def no_import(monkeypatch):
    """Importing a rendered package fails the test."""

    def refuse(*args, **kwargs):
        raise AssertionError("a chat or io build check imported its package")

    monkeypatch.setattr(runner_mod, "_import_main", refuse)


@pytest.mark.parametrize("template", ["chat", "io"])
async def test_build_check_runs_native(app, upstream_mock, no_import, template):
    owner = await _owner(app)
    pid = await _project(app, owner)
    up = Upstream(upstream_mock)
    files, cases = package(template=template)
    during: list[dict] = []

    async def on_case(result: CaseResult) -> None:
        [name] = list(app.state.native_checks)
        scope = parse(name)
        assert scope is not None and scope.project_id == pid and scope.env == "check"
        assert scope.session  # a session of its own
        # served by the native router at its scope name, as registered
        r = await app.state.native_http.get(f"/{name}/health")
        async with app.state.sessionmaker() as s:
            rows = list(
                await s.scalars(
                    select(NativeRun).where(
                        NativeRun.project_id == pid,
                        NativeRun.env == "check",
                        NativeRun.session == scope.session,
                    )
                )
            )
        during.append({"health": r.status_code, "rows": rows})

    results = await run_cases(app, owner, files, cases, on_case, project_id=pid)
    assert [r.passed for r in results] == [True, True, True]
    assert all(d["health"] == 200 for d in during)
    assert [len(d["rows"]) for d in during] == [1, 2, 3]  # one run per case, in Postgres
    assert {r.runtime_version for r in during[-1]["rows"]} == {RUNTIME_VERSION}
    assert len(up.bodies) == 3  # through Zerolag's gateway, metered like any test run
    assert all(c.cost_usd and c.cost_usd > 0 for c in results)


async def test_check_rows_removed(app, upstream_mock, no_import):
    owner = await _owner(app)
    pid = await _project(app, owner)
    Upstream(upstream_mock)
    files, cases = package()
    await run_cases(app, owner, files, cases, lambda r: None, project_id=pid)
    assert await _check_rows(app, pid) == 0
    assert app.state.native_checks == {}

    def boom(result: CaseResult) -> None:  # a run that ends with an error cleans up too
        raise RuntimeError("on_case failed")

    with pytest.raises(RuntimeError):
        await run_cases(app, owner, files, cases, boom, project_id=pid)
    assert await _check_rows(app, pid) == 0
    assert app.state.native_checks == {}


async def test_a_package_that_cant_be_read_doesnt_start(app, upstream_mock, no_import):
    owner = await _owner(app)
    pid = await _project(app, owner)
    up = Upstream(upstream_mock)
    files, cases = package()
    files["agent.yaml"] = files["agent.yaml"].replace("name:", "nom:")
    with pytest.raises(runner_mod.StartFailed) as e:
        await run_cases(app, owner, files, cases, lambda r: None, project_id=pid)
    assert str(e.value) == "The agent didn't start: This agent's package can't be read."
    assert up.bodies == [] and app.state.native_checks == {}


async def test_a_check_needs_its_project(app, upstream_mock, no_import):
    """Check rows belong to a project; a run without one (or with one that is gone) can't
    start, and says so plainly."""
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    for pid in (None, f"prj_{uuid.uuid4().hex}"):
        with pytest.raises(runner_mod.StartFailed) as e:
            await run_cases(app, owner, files, cases, lambda r: None, project_id=pid)
        assert str(e.value) == "The agent didn't start: its project is missing."


async def _version(app, owner: str):
    from test_versions import _two_versions_with_files

    pid, _b1, _b2, versions = await _two_versions_with_files(app, owner)
    return pid, versions


async def test_case_run_records_runtime_version(app, upstream_mock):
    owner = await _owner(app)
    pid, (v1, _v2) = await _version(app, owner)
    run_id = await runs.store_run(app, pid, owner, v1.number, [{"caseId": "a", "passed": True}])
    async with app.state.sessionmaker() as s:
        row = await s.get(CaseRun, run_id)
    assert row is not None and row.runtime_version == RUNTIME_VERSION


async def test_owner_case_run_records_runtime_version(app, upstream_mock):
    """The owner's own run of the saved tests on a chat build records the runtime too."""
    from test_case_runs import Judge, _setup
    from test_case_runs import _run as run_saved_api

    c, pid = await _setup(app, upstream_mock, Judge())
    body = await run_saved_api(c, pid)
    await c.aclose()
    async with app.state.sessionmaker() as s:
        row = await s.get(CaseRun, body["id"])
    assert row is not None and row.runtime_version == RUNTIME_VERSION


async def test_runtime_of_is_native_for_every_build(app):
    """Every build kind is checked inside Zerolag since plan 2 (task builds too)."""
    from test_generate_runner import _owner
    from test_runtime_preview import _ready_task_project

    from agents.native_helpers import deploy_native

    owner = await _owner(app)
    chat = await deploy_native(app, owner)
    _pid, task_build = await _ready_task_project(app, owner)
    async with app.state.sessionmaker() as s:
        assert await runs.runtime_of(s, chat.build_id) == RUNTIME_VERSION
        assert await runs.runtime_of(s, task_build) == RUNTIME_VERSION
        assert await runs.runtime_of(s, None) is None


async def test_check_rows_left_by_a_past_process_go_at_startup(app, monkeypatch):
    """A check cut short by a restart leaves its rows; startup removes them (each cleanup on
    its own: one failing doesn't keep the other from running). Deployed rows stay."""
    from test_generate_runner import _owner

    from zerolag.agents import store
    from zerolag.runtime import preview

    owner = await _owner(app)
    pid = await _project(app, owner)
    async with app.state.sessionmaker() as s:
        for env, session in (("check", "run1"), ("deployed", "")):
            s.add(
                NativeRun(
                    project_id=pid,
                    env=env,
                    session=session,
                    id=f"run_{env}",
                    status="succeeded",
                    input_json='"hi"',
                    runtime_version=RUNTIME_VERSION,
                )
            )
        await s.commit()
    real = store.delete_env

    async def preview_fails(sessions, env):
        if env == "preview":
            raise RuntimeError("the preview cleanup failed")
        await real(sessions, env)

    monkeypatch.setattr(store, "delete_env", preview_fails)
    await preview.startup(app)
    try:
        assert await _check_rows(app, pid) == 0
        async with app.state.sessionmaker() as s:
            left = await s.scalar(
                select(func.count()).select_from(NativeRun).where(NativeRun.project_id == pid)
            )
        assert left == 1
    finally:
        app.state.preview_reaper.cancel()
