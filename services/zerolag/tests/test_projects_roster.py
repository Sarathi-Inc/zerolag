"""GET /api/projects: the Agents list's numbers per project (job, version, saved tests, this
week, needs you), each owner-scoped."""

from datetime import UTC, datetime, timedelta

from test_home_routes import _add, _approval, _employee, _job, _monday_utc, _project, _thread, _user

from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.roster import week_start
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.versions.models import AgentVersion, CaseRun


async def _listed(c) -> dict[str, dict]:
    r = await c.get("/api/projects")
    assert r.status_code == 200, r.text
    return {p["id"]: p for p in r.json()}


def _version(pid, owner, number) -> AgentVersion:
    # An unbuilt (employee-style) version: a plan version and its learned rules, no build.
    return AgentVersion(
        project_id=pid,
        owner_id=owner,
        number=number,
        prd_version=number,
        rules="",
        kind="plan",
        summary=f"v{number}",
    )


async def test_an_employees_numbers(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Helper")
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    since = _monday_utc(now)
    await _add(
        app,
        PrdVersion(project_id=agent, owner_id=owner, version=1, data={"job": "Old job"}),
        PrdVersion(project_id=agent, owner_id=owner, version=2, data={"job": "Sorts the inbox"}),
        _version(agent, owner, 1),
        _version(agent, owner, 2),
        CaseRun(
            project_id=agent,
            owner_id=owner,
            version_number=1,
            status="done",
            passed=4,
            total=5,
            created_at=now - timedelta(hours=1),
        ),
        CaseRun(project_id=agent, owner_id=owner, version_number=2, status="running"),
        _job(owner, thread, agent, "done", created=since, ended=now),
        _job(owner, thread, agent, "done", created=since, ended=now),
        _job(owner, thread, agent, "done", created=since, ended=since - timedelta(days=1)),
    )
    row = (await _listed(c))[agent]
    assert row["job"] == "Sorts the inbox"
    assert row["version"] == 2
    assert (row["tests_passed"], row["tests_total"]) == (4, 5)
    assert row["runs_week"] == 2
    assert row["needs_you"] is False


async def test_a_pinned_version_is_the_live_one(app):
    c, owner = await _user(app)
    pid = await _project(app, owner, "Bot")
    v1 = _version(pid, owner, 1)
    await _add(app, v1, _version(pid, owner, 2))
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    assert (await _listed(c))[pid]["version"] == 1


async def test_an_employee_needs_you(app):
    c, owner = await _user(app)
    asking = await _employee(app, owner, "Asks")
    stopped = await _employee(app, owner, "Stopped")
    calm = await _employee(app, owner, "Calm")
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    await _add(
        app,
        _approval(owner, agent=asking),
        _job(owner, thread, stopped, "done", created=now - timedelta(hours=2), ended=now),
        _job(owner, thread, stopped, "error", created=now - timedelta(hours=1), ended=now),
        _job(owner, thread, calm, "error", created=now - timedelta(hours=2), ended=now),
        _job(owner, thread, calm, "done", created=now - timedelta(hours=1), ended=now),
    )
    listed = await _listed(c)
    assert listed[asking]["needs_you"] is True
    assert listed[stopped]["needs_you"] is True
    assert listed[calm]["needs_you"] is False


async def test_a_deployed_agents_calls_this_week(app):
    c, owner = await _user(app)
    pid = await _project(app, owner, "Api")
    runtime = AgentRuntime(project_id=pid, owner_id=owner, slug="api", deployed_status="running")
    await _add(app, runtime)
    agent_token = ModelToken(
        owner_id=owner,
        agent_id=runtime.id,
        purpose="agent",
        name="a",
        token_hash="h-agent",
        prefix="zl",
    )
    test_token = ModelToken(
        owner_id=owner,
        agent_id=runtime.id,
        purpose="preview",
        name="p",
        token_hash="h-preview",
        prefix="zl",
    )
    await _add(app, agent_token, test_token)
    now = datetime.now(UTC)

    def call(token, at):
        return UsageEvent(
            owner_id=owner,
            agent_id=runtime.id,
            token_id=token.id,
            model_id="m",
            cost_usd=0,
            status_code=200,
            latency_ms=1,
            streamed=False,
            created_at=at,
        )

    await _add(
        app,
        call(agent_token, now),
        call(agent_token, now),
        call(agent_token, _monday_utc(now) - timedelta(hours=1)),
        call(test_token, now),  # a test session isn't the deployed agent's
    )
    row = (await _listed(c))[pid]
    assert row["runs_week"] == 2
    assert "version" not in row and "tests_total" not in row and "job" not in row


async def test_numbers_are_the_owners_own(app):
    c, _ = await _user(app)
    other_c, other = await _user(app, "b@example.com")
    theirs = await _employee(app, other, "Theirs")
    await _add(app, _version(theirs, other, 3), _approval(other, agent=theirs))
    assert theirs not in await _listed(c)
    mine = await _listed(other_c)
    assert mine[theirs]["version"] == 3 and mine[theirs]["needs_you"] is True


def test_week_starts_monday_in_the_persons_zone():
    # Sunday 23:30 UTC is already Monday in Kolkata
    now = datetime(2026, 12, 13, 23, 30, tzinfo=UTC)
    assert week_start(None, now) == datetime(2026, 12, 7, tzinfo=UTC)
    assert week_start("Not/AZone", now) == datetime(2026, 12, 7, tzinfo=UTC)
    kolkata = week_start("Asia/Kolkata", now)
    assert kolkata.date().isoformat() == "2026-12-14"
    assert (kolkata.hour, kolkata.minute) == (0, 0)
