"""The release check (`python -m zerolag.agents.release_check`): when the in-process runtime
changes (`RUNTIME_VERSION`), every deployed native agent's saved tests run again on its
deployed build and are compared with the last run on another runtime. The runs are faked
here: no model is called."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, update
from test_case_runs import Judge, _setup

from zerolag.agents import release_check
from zerolag.agents.scope import AgentScope
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.models import Project
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import runs
from zerolag.versions.models import AgentVersion, CaseRun, SavedCase


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _deployed(app, upstream_mock, slug: str = "refund") -> tuple[str, str, list[str]]:
    """A chat agent deployed inside Zerolag at v1, with two saved cases: (project, owner,
    case ids)."""
    c, pid = await _setup(app, upstream_mock, Judge())
    await c.aclose()
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        v1 = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 1)
        )
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        if rt is None:
            rt = AgentRuntime(project_id=pid, owner_id=project.owner_id)
            s.add(rt)
        rt.slug = slug
        rt.deployed_build_id = v1.build_id
        rt.deployed_container = AgentScope(pid, "deployed").name()
        rt.deployed_status = "running"
        rt.agent_key_hash = "hash"
        ids = list(
            await s.scalars(
                select(SavedCase.id)
                .where(SavedCase.project_id == pid)
                .order_by(SavedCase.created_at)
            )
        )
        owner = project.owner_id
        await s.commit()
    return pid, owner, ids


async def _stored(app, pid, owner, passed: dict[str, bool], runtime: str | None) -> str:
    run_id = await runs.store_run(
        app, pid, owner, 1, [{"caseId": k, "passed": v} for k, v in passed.items()]
    )
    async with app.state.sessionmaker() as s:
        await s.execute(update(CaseRun).where(CaseRun.id == run_id).values(runtime_version=runtime))
        await s.commit()
    return run_id


class FakeRuns:
    def __init__(self, passed: dict[str, bool]) -> None:
        self.passed = passed
        self.calls: list[tuple] = []

    async def __call__(self, app, project_id, owner_id, build_id, *a, **kw):
        self.calls.append((project_id, owner_id, build_id))
        return [
            {"caseId": k, "passed": v, "failures": [] if v else ["Nope."], "input": "x"}
            for k, v in self.passed.items()
        ]


async def _runs_of(app, pid) -> list[CaseRun]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(CaseRun).where(CaseRun.project_id == pid).order_by(CaseRun.created_at)
            )
        )


def _out() -> tuple[list[str], object]:
    lines: list[str] = []
    return lines, lambda *a: lines.append(" ".join(str(x) for x in a))


async def test_release_check_finds_regression(app, upstream_mock, monkeypatch):
    pid, owner, (x, y) = await _deployed(app, upstream_mock)
    await _stored(app, pid, owner, {x: True, y: False}, "agents-0")
    # a later run on this same runtime is not what the check compares with
    await _stored(app, pid, owner, {x: False, y: False}, RUNTIME_VERSION)
    fake = FakeRuns({x: False, y: True})
    monkeypatch.setattr(release_check.runs, "run_saved", fake)
    lines, out = _out()
    code = await release_check.run(app, yes=True, accept=False, out=out)
    assert code == 1
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
    assert fake.calls == [(pid, owner, rt.deployed_build_id)]
    text = "\n".join(lines)
    assert "Refund" in text and x in text and "regress" in text.lower()
    # the new results are stored on this runtime
    newest = (await _runs_of(app, pid))[-1]
    assert newest.runtime_version == RUNTIME_VERSION and newest.version_number == 1
    assert (newest.total, newest.passed) == (2, 1)

    report = await release_check.check(app)
    assert (report.agents, report.cases) == (1, 2)
    assert report.regressions == [(pid, x, "Refund")]


async def test_release_check_without_regressions_passes(app, upstream_mock, monkeypatch):
    pid, owner, (x, y) = await _deployed(app, upstream_mock)
    await _stored(app, pid, owner, {x: True, y: False}, None)  # a container-era run
    monkeypatch.setattr(release_check.runs, "run_saved", FakeRuns({x: True, y: False}))
    lines, out = _out()
    assert await release_check.run(app, yes=True, accept=False, out=out) == 0
    assert "regress" not in "\n".join(lines).lower().replace("no regressions", "")


async def test_release_check_accept(app, upstream_mock, monkeypatch):
    pid, owner, (x, y) = await _deployed(app, upstream_mock)
    await _stored(app, pid, owner, {x: True, y: True}, "agents-0")
    monkeypatch.setattr(release_check.runs, "run_saved", FakeRuns({x: False, y: True}))
    lines, out = _out()
    code = await release_check.run(app, yes=True, accept=True, out=out)
    assert code == 0
    text = "\n".join(lines)
    assert x in text and "accepted" in text.lower() and RUNTIME_VERSION in text


async def test_release_check_asks_before_spending(app, upstream_mock, monkeypatch):
    pid, owner, (x, y) = await _deployed(app, upstream_mock)
    await _stored(app, pid, owner, {x: True, y: True}, "agents-0")
    before = len(await _runs_of(app, pid))

    async def refuse(*a, **kw):
        raise AssertionError("the release check ran cases without asking")

    monkeypatch.setattr(release_check.runs, "run_saved", refuse)
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return "n"

    lines, out = _out()
    code = await release_check.run(app, yes=False, accept=False, ask=ask, out=out)
    assert code == 1
    assert len(asked) == 1
    text = "\n".join(lines + asked)
    assert "1 agent" in text and "2 saved test cases" in text and "metered" in text
    assert len(await _runs_of(app, pid)) == before  # nothing ran, nothing stored


async def test_release_check_skips_container_and_undeployed_agents(app, upstream_mock, monkeypatch):
    pid, _owner, _ids = await _deployed(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == pid)
            .values(deployed_container="zl-deployed-refund")
        )
        await s.commit()
    fake = FakeRuns({})
    monkeypatch.setattr(release_check.runs, "run_saved", fake)
    report = await release_check.check(app)
    assert (report.agents, report.cases, report.regressions) == (0, 0, [])
    assert fake.calls == []


def test_release_check_arguments():
    args = release_check.parse_args(["--yes", "--accept"])
    assert args.yes and args.accept
    args = release_check.parse_args([])
    assert not args.yes and not args.accept


async def _without_version(app, upstream_mock) -> str:
    """Another deployed native agent whose deployed build has no version."""
    from zerolag.generate.models import Build

    pid, owner, _ids = await _deployed(app, upstream_mock, "unversioned")
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == pid)
            .values(deployed_build_id=b.id)
        )
        await s.commit()
    return pid


async def test_an_agent_without_a_version_is_listed_unchecked(app, upstream_mock, monkeypatch):
    pid = await _without_version(app, upstream_mock)
    fake = FakeRuns({})
    monkeypatch.setattr(release_check.runs, "run_saved", fake)
    report = await release_check.check(app)
    assert [p for p, _why in report.unchecked] == [pid]
    assert any(pid in line and "unchecked" in line for line in report.lines)
    assert fake.calls == []
    lines, out = _out()
    assert await release_check.run(app, yes=True, accept=False, out=out) == 1
    assert any(pid in line for line in lines)
    lines, out = _out()
    assert await release_check.run(app, yes=True, accept=True, out=out) == 0
    assert "accepted" in "\n".join(lines).lower()


async def test_an_agent_without_a_version_or_saved_cases_is_skipped(
    app, upstream_mock, monkeypatch
):
    """No version and no saved cases: nothing to run, so it isn't listed unchecked."""
    from sqlalchemy import delete

    pid = await _without_version(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        await s.execute(delete(SavedCase).where(SavedCase.project_id == pid))
        await s.commit()
    fake = FakeRuns({})
    monkeypatch.setattr(release_check.runs, "run_saved", fake)
    report = await release_check.check(app)
    assert report.unchecked == [] and report.agents == 0
    assert not any(pid in line for line in report.lines)
    assert fake.calls == []
    lines, out = _out()
    assert await release_check.run(app, yes=True, accept=False, out=out) == 0
    assert not any(pid in line for line in lines)


async def test_one_agent_failing_unexpectedly_never_stops_the_report(
    app, upstream_mock, monkeypatch, caplog
):
    """Any error while checking one agent: it is listed unchecked (logged without the
    error's text), the others are still checked, and the check exits 1 unless --accept."""
    first, _owner1, _ids = await _deployed(app, upstream_mock)
    second, owner2, (c, d) = await _deployed(app, upstream_mock, "second")
    secret = "https://internal.example/zlp_supersecret"
    good = FakeRuns({c: True, d: True})

    async def flaky(app_, project_id, owner_id, build_id, *args, **kw):
        if project_id == first:
            raise RuntimeError(secret)
        return await good(app_, project_id, owner_id, build_id)

    monkeypatch.setattr(release_check.runs, "run_saved", flaky)
    lines, out = _out()
    with caplog.at_level("WARNING"):
        code = await release_check.run(app, yes=True, accept=False, out=out)
    assert code == 1
    text = "\n".join(lines)
    assert first in text and "failed unexpectedly" in text and secret not in text
    assert good.calls == [(second, owner2, good.calls[0][2])]  # the other agent still ran
    assert secret not in caplog.text and first in caplog.text
    lines, out = _out()
    assert await release_check.run(app, yes=True, accept=True, out=out) == 0
