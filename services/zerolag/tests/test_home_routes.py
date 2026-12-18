"""GET /api/home: the briefing's needs, team, week and feed, for the signed-in owner only."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
from test_builder_loop import PW

from zerolag.accounts.models import User
from zerolag.assistant.models import (
    AssistantJob,
    AssistantMessage,
    AssistantStep,
    AssistantThread,
)
from zerolag.builder.models import PrdVersion, Project
from zerolag.connections.models import Approval, Connection
from zerolag.employees.models import Employee
from zerolag.improve.models import Improvement
from zerolag.memory.models import Memory
from zerolag.runtime.models import AgentRuntime
from zerolag.versions.models import AgentChange, AgentVersion, CaseRun

CALM_TEAM = {
    "employees": 0,
    "working": 0,
    "paused": 0,
    "needs_you": 0,
    "deployed": 0,
    "teams": 0,
}


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email="a@example.com") -> tuple[httpx.AsyncClient, str]:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _home(c: httpx.AsyncClient) -> dict:
    r = await c.get("/api/home")
    assert r.status_code == 200, r.text
    return r.json()


def _monday_utc(now: datetime) -> datetime:
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())


async def _add(app, *rows) -> None:
    async with app.state.sessionmaker() as s:
        for row in rows:
            s.add(row)
            await s.flush()
        await s.commit()


async def _project(app, owner, title="Mailer") -> str:
    p = Project(owner_id=owner, title=title, prompt="x")
    await _add(app, p)
    return p.id


async def _employee(app, owner, title="Ava", status="active") -> str:
    pid = await _project(app, owner, title)
    await _add(app, Employee(project_id=pid, owner_id=owner, prd_version=1, status=status))
    return pid


async def _thread(app, owner) -> str:
    t = AssistantThread(owner_id=owner, title="t")
    await _add(app, t)
    return t.id


def _job(owner, thread, agent, status, *, created=None, ended=None) -> AssistantJob:
    return AssistantJob(
        thread_id=thread,
        owner_id=owner,
        agent_id=agent,
        kind="employee",
        model="m",
        status=status,
        max_steps=1,
        max_usd=Decimal(1),
        max_seconds=1,
        input_json="",
        created_at=created or datetime.now(UTC),
        ended_at=ended,
    )


def _approval(owner, status="pending", agent=None, decided=None) -> Approval:
    now = datetime.now(UTC)
    return Approval(
        owner_id=owner,
        agent_id=agent,
        status=status,
        dedupe_key=f"k-{status}-{now.timestamp()}",
        expires_at=now + timedelta(hours=1),
        decided_at=decided,
    )


def _memory(owner, status="waiting") -> Memory:
    return Memory(
        owner_id=owner,
        text="Prefers mornings",
        kind="preference",
        basis="stated",
        source_kind="chat",
        status=status,
        text_hash="h",
    )


async def _version(app, pid, owner) -> str:
    v = AgentVersion(
        project_id=pid,
        owner_id=owner,
        number=1,
        kind="plan",
        summary="v1",
        rules="",
        prd_version=1,
    )
    await _add(app, v)
    return v.id


async def test_new_account_is_calm(app):
    c, _ = await _user(app)
    body = await _home(c)
    assert body["needs"] == []
    assert body["feed"] == []
    assert body["team"] == CALM_TEAM
    assert body["week"]["jobs_done"] == 0


async def test_needs_lists_each_kind(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Ava")
    thread = await _thread(app, owner)
    v = await _version(app, agent, owner)
    now = datetime.now(UTC)
    await _add(
        app,
        _approval(owner),
        _approval(owner),
        _approval(owner, status="expired"),
        Improvement(
            project_id=agent,
            owner_id=owner,
            base_version_id=v,
            status="review",
            candidate_passed=18,
            candidate_total=18,
        ),
        Connection(owner_id=owner, provider="composio", app="gmail", status="expired"),
        Connection(owner_id=owner, provider="composio", app="slack", status="active"),
        _memory(owner),
        _memory(owner),
        _memory(owner, status="active"),
        _job(owner, thread, agent, "done", created=now - timedelta(hours=2), ended=now),
        _job(owner, thread, agent, "error", created=now - timedelta(hours=1), ended=now),
    )
    needs = (await _home(c))["needs"]
    assert [n["kind"] for n in needs] == [
        "approvals",
        "proposal",
        "connection",
        "memories",
        "stopped",
    ]
    assert [n["count"] for n in needs] == [2, 1, 1, 2, 1]
    proposal = needs[1]
    assert (proposal["agent_id"], proposal["agent_name"]) == (agent, "Ava")
    assert (proposal["passed"], proposal["total"]) == (18, 18)
    assert needs[2]["app"] == "gmail"
    assert (needs[4]["agent_id"], needs[4]["agent_name"]) == (agent, "Ava")


async def test_a_later_good_run_clears_stopped(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner)
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    await _add(
        app,
        _job(owner, thread, agent, "error", created=now - timedelta(hours=2), ended=now),
        _job(owner, thread, agent, "done", created=now - timedelta(hours=1), ended=now),
    )
    assert (await _home(c))["needs"] == []


async def test_team_counts(app):
    c, owner = await _user(app)
    await _employee(app, owner, "Paused", status="paused")
    busy = await _employee(app, owner, "Busy")
    thread = await _thread(app, owner)
    deployed = await _project(app, owner, "Deployed")
    await _add(
        app,
        _job(owner, thread, busy, "running"),
        AgentRuntime(project_id=deployed, owner_id=owner, slug="dep", deployed_status="running"),
    )
    team = (await _home(c))["team"]
    assert team == {
        "employees": 2,
        "working": 1,
        "paused": 1,
        "needs_you": 0,
        "deployed": 1,
        "teams": 0,
    }


async def test_home_counts_teams(app):
    c, owner = await _user(app)
    _, stranger = await _user(app, "b@example.com")
    lead = await _project(app, owner, "Lead")
    plain = await _project(app, owner, "Plain")
    theirs = await _project(app, stranger, "Theirs")
    team = {"members": [{"role": "r", "why": "w", "agentId": plain}], "how": "h"}
    # the active plan is version 2; version 1 (not active) has a team too
    old_lead = await _project(app, owner, "Old lead")
    await _add(
        app,
        PrdVersion(project_id=lead, owner_id=owner, version=1, data={"team": team}),
        PrdVersion(project_id=plain, owner_id=owner, version=1, data={"team": None}),
        PrdVersion(project_id=theirs, owner_id=stranger, version=1, data={"team": team}),
        PrdVersion(project_id=old_lead, owner_id=owner, version=1, data={"team": team}),
        PrdVersion(project_id=old_lead, owner_id=owner, version=2, data={}),
        Employee(project_id=lead, owner_id=owner, prd_version=1),
        Employee(project_id=plain, owner_id=owner, prd_version=1),
        Employee(project_id=theirs, owner_id=stranger, prd_version=1),
        Employee(project_id=old_lead, owner_id=owner, prd_version=2),
    )
    assert (await _home(c))["team"]["teams"] == 1


async def test_team_needs_you_counts_employees_waiting_on_you(app):
    c, owner = await _user(app)
    asking = await _employee(app, owner, "Asking")
    stopped = await _employee(app, owner, "Stopped")
    await _employee(app, owner, "Fine")
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    await _add(
        app,
        _approval(owner, agent=asking),
        _approval(owner, agent=asking),
        _job(owner, thread, stopped, "error", ended=now),
    )
    assert (await _home(c))["team"]["needs_you"] == 2


async def test_week_counts(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner)
    other = await _project(app, owner, "Other")
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    since = _monday_utc(now)
    last_week = since - timedelta(days=1)
    await _add(
        app,
        _job(owner, thread, agent, "done", created=since, ended=now),
        _job(owner, thread, agent, "done", created=since, ended=now),
        _job(owner, thread, agent, "error", created=since, ended=now),
        _job(owner, thread, agent, "done", created=last_week, ended=last_week),
        CaseRun(
            project_id=agent,
            owner_id=owner,
            version_number=1,
            status="done",
            passed=3,
            total=5,
            created_at=now - timedelta(hours=2),
        ),
        CaseRun(
            project_id=agent,
            owner_id=owner,
            version_number=2,
            status="done",
            passed=5,
            total=5,
            created_at=now - timedelta(hours=1),
        ),
        CaseRun(
            project_id=agent,
            owner_id=owner,
            version_number=3,
            status="running",
            created_at=now,
        ),
        CaseRun(
            project_id=other, owner_id=owner, version_number=1, status="done", passed=2, total=3
        ),
        AgentChange(project_id=agent, owner_id=owner, kind="version", summary="v2"),
        AgentChange(project_id=agent, owner_id=owner, kind="version", summary="v3"),
        AgentChange(project_id=agent, owner_id=owner, kind="revert", summary="back"),
        AgentChange(project_id=agent, owner_id=owner, kind="case_added", summary="case"),
        AgentChange(
            project_id=agent, owner_id=owner, kind="version", summary="old", created_at=last_week
        ),
    )
    week = (await _home(c))["week"]
    assert week == {
        "since": since.isoformat().replace("+00:00", "Z"),
        "since_date": since.date().isoformat(),
        "jobs_done": 2,
        "tests_passed": 7,
        "tests_total": 8,
        "versions_approved": 2,
        "reverts": 1,
    }


async def test_week_counts_employees_jobs_and_delegate_tasks(app):
    c, owner = await _user(app)
    employee = await _employee(app, owner)
    # The hidden Assistant project: an agent row with no Employee row.
    assistant = Project(owner_id=owner, kind="assistant", title="Assistant", prompt="")
    await _add(app, assistant)
    thread = await _thread(app, owner)
    now = datetime.now(UTC)
    await _add(
        app,
        _job(owner, thread, assistant.id, "done", created=now, ended=now),
        _job(owner, thread, employee, "done", created=now, ended=now),
    )
    body = await _home(c)
    # the employee's job, and the Delegate task the Assistant's job finished
    assert body["week"]["jobs_done"] == 2
    assert sorted(i["kind"] for i in body["feed"]) == ["delegate_done", "job_done"]


async def test_feed_covers_the_last_7_days_newest_first(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Ava")
    thread = await _thread(app, owner)
    v = await _version(app, agent, owner)
    now = datetime.now(UTC)
    days_ago = now - timedelta(days=3)
    old = now - timedelta(days=7, minutes=5)
    await _add(
        app,
        _job(owner, thread, agent, "done", created=old, ended=old),
        _job(owner, thread, agent, "error", created=days_ago, ended=days_ago),
        _job(owner, thread, agent, "done", created=now, ended=now - timedelta(minutes=1)),
        Improvement(
            project_id=agent,
            owner_id=owner,
            base_version_id=v,
            status="review",
            created_at=now - timedelta(minutes=30),
            finished_at=now - timedelta(minutes=20),
        ),
        AgentChange(
            project_id=agent,
            owner_id=owner,
            kind="version",
            summary="v2",
            created_at=now - timedelta(minutes=10),
        ),
        AgentChange(
            project_id=agent,
            owner_id=owner,
            kind="revert",
            summary="back",
            created_at=now - timedelta(minutes=5),
        ),
        _approval(owner, status="done", agent=agent, decided=now - timedelta(minutes=3)),
        _approval(owner, status="rejected", agent=agent, decided=now - timedelta(minutes=2)),
        _approval(owner, status="expired", agent=agent, decided=now - timedelta(minutes=2)),
    )
    feed = (await _home(c))["feed"]
    assert [f["kind"] for f in feed] == [
        "job_done",
        "approval_rejected",
        "approval_approved",
        "revert",
        "version",
        "proposal",
        "job_error",
    ]
    assert all((f["agent_id"], f["agent_name"]) == (agent, "Ava") for f in feed)
    assert feed[0]["at"] == (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")

    await _add(app, *(_job(owner, thread, agent, "done", ended=now) for _ in range(35)))
    assert len((await _home(c))["feed"]) == 30


async def test_home_is_owner_scoped(app):
    c, _ = await _user(app)
    other_c, other = await _user(app, "b@example.com")
    agent = await _employee(app, other, "Theirs")
    thread = await _thread(app, other)
    now = datetime.now(UTC)
    await _add(
        app,
        _approval(other),
        _approval(other, status="done", agent=agent, decided=now),
        _memory(other),
        Connection(owner_id=other, provider="composio", app="gmail", status="error"),
        _job(owner=other, thread=thread, agent=agent, status="done", ended=now),
        _job(owner=other, thread=thread, agent=agent, status="error", ended=now),
        AgentRuntime(project_id=agent, owner_id=other, slug="theirs", deployed_status="running"),
        CaseRun(
            project_id=agent, owner_id=other, version_number=1, status="done", passed=1, total=1
        ),
        AgentChange(project_id=agent, owner_id=other, kind="version", summary="v2"),
    )
    body = await _home(c)
    assert body["needs"] == []
    assert body["feed"] == []
    assert body["team"] == CALM_TEAM
    week = body["week"]
    assert (week["jobs_done"], week["tests_total"], week["versions_approved"]) == (0, 0, 0)
    theirs = await _home(other_c)
    assert theirs["week"]["jobs_done"] == 1
    assert theirs["team"]["employees"] == 1


async def test_week_bounds_fall_back_to_utc(app):
    c, owner = await _user(app)
    async with app.state.sessionmaker() as s:
        (await s.get(User, owner)).timezone = "Not/AZone"
        await s.commit()
    week = (await _home(c))["week"]
    monday = _monday_utc(datetime.now(UTC))
    assert week["since"] == monday.isoformat().replace("+00:00", "Z")
    assert week["since_date"] == monday.date().isoformat()


async def test_week_starts_monday_in_the_persons_zone(app):
    c, owner = await _user(app)
    async with app.state.sessionmaker() as s:
        (await s.get(User, owner)).timezone = "Asia/Kolkata"
        await s.commit()
    week = (await _home(c))["week"]
    local = datetime.fromisoformat(week["since"]).astimezone(ZoneInfo("Asia/Kolkata"))
    assert (local.weekday(), local.hour, local.minute) == (0, 0, 0)
    # The local date, not the UTC one (Monday 00:00 IST is Sunday in UTC).
    assert week["since_date"] == local.date().isoformat()


async def test_needs_session(app):
    c, _ = await _user(app)
    for headers in ({"Authorization": "Bearer zlm_x"}, {"X-Api-Key": "x"}):
        r = await c.get("/api/home", headers=headers)
        assert r.status_code == 403


async def _improvement(app, owner, status, *, created, finished, **kw) -> None:
    agent = await _employee(app, owner, "Ava")
    v = await _version(app, agent, owner)
    await _add(
        app,
        Improvement(
            project_id=agent,
            owner_id=owner,
            base_version_id=v,
            status=status,
            created_at=created,
            finished_at=finished,
            **kw,
        ),
    )


async def test_feed_leaves_out_a_proposal_discarded_today(app):
    c, owner = await _user(app)
    now = datetime.now(UTC)
    # Made two days ago, discarded today: discarding rewrites finished_at to now.
    await _improvement(app, owner, "discarded", created=now - timedelta(days=2), finished=now)
    assert (await _home(c))["feed"] == []


async def test_feed_leaves_out_a_failed_then_discarded_run(app):
    c, owner = await _user(app)
    now = datetime.now(UTC)
    hour_ago = now - timedelta(hours=1)
    await _improvement(
        app, owner, "discarded", created=hour_ago, finished=now, error="It didn't finish."
    )
    assert (await _home(c))["feed"] == []


async def test_feed_shows_an_approved_proposal_when_it_reached_review(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Ava")
    v = await _version(app, agent, owner)
    now = datetime.now(UTC)
    reviewed = now - timedelta(hours=3)
    await _add(
        app,
        Improvement(
            project_id=agent,
            owner_id=owner,
            base_version_id=v,
            status="approved",
            created_at=now - timedelta(hours=4),
            finished_at=reviewed,
            approved_at=now,
        ),
    )
    feed = (await _home(c))["feed"]
    assert [(f["kind"], f["at"]) for f in feed] == [
        ("proposal", reviewed.isoformat().replace("+00:00", "Z"))
    ]


# --- Delegate: its OKs, its receipts, its tasks ---------------------------------------------------


async def _assistant(app, owner) -> str:
    p = Project(owner_id=owner, kind="assistant", title="Assistant", prompt="")
    await _add(app, p)
    return p.id


async def _delegate_thread(app, owner, title="Plan a trip") -> str:
    t = AssistantThread(owner_id=owner, title=title)
    await _add(app, t)
    return t.id


async def test_needs_has_delegate_row(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Ava")
    delegate = await _assistant(app, owner)
    await _add(
        app,
        _approval(owner, agent=agent),
        _approval(owner, agent=delegate),
        _approval(owner, agent=delegate),
        _memory(owner),
    )
    needs = (await _home(c))["needs"]
    assert [(n["kind"], n["count"]) for n in needs] == [
        ("approvals", 1),
        ("delegate", 2),
        ("memories", 1),
    ]
    # only Delegate's OKs waiting: no approvals row
    c2, owner2 = await _user(app, "b@example.com")
    await _add(app, _approval(owner2, agent=await _assistant(app, owner2)))
    assert [(n["kind"], n["count"]) for n in (await _home(c2))["needs"]] == [("delegate", 1)]
    # an OK no job's step left behind: no task to point at
    assert (await _home(c2))["needs"][0]["thread_id"] is None


async def test_needs_delegate_row_points_at_the_waiting_task(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    running = await _delegate_thread(app, owner, "Still running")
    waiting = await _delegate_thread(app, owner, "Waiting for OK")
    older = await _delegate_thread(app, owner, "Older OK")
    now = datetime.now(UTC)
    run_job = _job(owner, running, delegate, "running", created=now)
    wait_job = _job(owner, waiting, delegate, "waiting", created=now - timedelta(minutes=2))
    old_job = _job(owner, older, delegate, "waiting", created=now - timedelta(minutes=9))
    old_ok = _approval(owner, agent=delegate)
    old_ok.created_at = now - timedelta(minutes=8)
    new_ok = _approval(owner, agent=delegate)
    new_ok.dedupe_key += "-new"
    new_ok.created_at = now - timedelta(minutes=1)
    await _add(app, run_job, wait_job, old_job, old_ok, new_ok)
    await _add(
        app,
        AssistantStep(job_id=old_job.id, seq=1, kind="tool", name="x", approval_id=old_ok.id),
        AssistantStep(job_id=wait_job.id, seq=1, kind="tool", name="x", approval_id=new_ok.id),
    )
    (need,) = (await _home(c))["needs"]
    assert (need["kind"], need["count"], need["thread_id"]) == ("delegate", 2, waiting)


async def test_feed_delegate_approval_carries_its_task(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    agent = await _employee(app, owner, "Ava")
    task = await _delegate_thread(app, owner)
    employee_thread = await _thread(app, owner)
    now = datetime.now(UTC)
    job = _job(owner, task, delegate, "done", created=now, ended=now)
    ejob = _job(owner, employee_thread, agent, "done", created=now, ended=now)
    ok = _approval(owner, status="done", agent=delegate, decided=now - timedelta(minutes=1))
    eok = _approval(owner, status="done", agent=agent, decided=now - timedelta(minutes=2))
    eok.dedupe_key += "-e"
    await _add(app, job, ejob, ok, eok)
    await _add(
        app,
        AssistantStep(job_id=job.id, seq=1, kind="tool", name="x", approval_id=ok.id),
        AssistantStep(job_id=ejob.id, seq=1, kind="tool", name="x", approval_id=eok.id),
    )
    feed = [f for f in (await _home(c))["feed"] if f["kind"] == "approval_approved"]
    assert [(f["agent_name"], f["thread_id"]) for f in feed] == [("Delegate", task), ("Ava", None)]


async def test_feed_has_one_receipt_per_delegate_task(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    trip = await _delegate_thread(app, owner, "Plan a trip")
    broke = await _delegate_thread(app, owner, "Broke")
    old = await _delegate_thread(app, owner, "Old")
    now = datetime.now(UTC)
    earlier, later = now - timedelta(hours=2), now - timedelta(minutes=5)
    long_ago = now - timedelta(days=7, minutes=5)  # past the feed window
    await _add(
        app,
        _job(owner, trip, delegate, "done", created=earlier, ended=earlier),
        _job(owner, trip, delegate, "done", created=later, ended=later),  # a reply
        _job(owner, broke, delegate, "done", created=earlier, ended=earlier),
        _job(owner, broke, delegate, "error", created=later, ended=later),
        _job(owner, old, delegate, "done", created=long_ago, ended=long_ago),
        _approval(owner, status="done", agent=delegate, decided=now - timedelta(minutes=1)),
    )
    feed = (await _home(c))["feed"]
    receipts = [f for f in feed if f["kind"] == "delegate_done"]
    assert [(f["thread_id"], f["title"], f["at"]) for f in receipts] == [
        (trip, "Plan a trip", later.isoformat().replace("+00:00", "Z"))
    ]
    (approved,) = [f for f in feed if f["kind"] == "approval_approved"]
    assert approved["agent_name"] == "Delegate"
    assert (approved["thread_id"], approved["title"]) == (None, None)


async def test_week_counts_delegate_tasks(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner)
    delegate = await _assistant(app, owner)
    employee_thread = await _thread(app, owner)
    one, two = await _delegate_thread(app, owner), await _delegate_thread(app, owner)
    now = datetime.now(UTC)
    last_week = _monday_utc(now) - timedelta(days=1)
    await _add(
        app,
        _job(owner, employee_thread, agent, "done", created=now, ended=now),
        _job(owner, one, delegate, "done", created=now, ended=now),
        _job(owner, one, delegate, "done", created=now, ended=now),  # same task
        _job(owner, two, delegate, "error", created=now, ended=now),
        _job(owner, two, delegate, "done", created=last_week, ended=last_week),
    )
    assert (await _home(c))["week"]["jobs_done"] == 2


def _said(thread, kind, *, job=None, role="assistant", at=None) -> AssistantMessage:
    """A message row (its body is never read by Home)."""
    return AssistantMessage(
        thread_id=thread,
        job_id=job,
        role=role,
        kind=kind,
        body_json="",
        created_at=at or datetime.now(UTC),
    )


async def test_question_task_is_not_a_receipt_or_counted_done(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    asking = await _delegate_thread(app, owner, "Plan the offsite")
    answered = await _delegate_thread(app, owner, "Plan a trip")
    now = datetime.now(UTC)
    earlier, later = now - timedelta(minutes=10), now - timedelta(minutes=2)
    ask_job = _job(owner, asking, delegate, "done", created=earlier, ended=earlier)
    # a task that asked, was answered, then finished: one receipt, at its last job
    first = _job(owner, answered, delegate, "done", created=earlier, ended=earlier)
    second = _job(owner, answered, delegate, "done", created=later, ended=later)
    await _add(app, ask_job, first, second)
    await _add(
        app,
        _said(asking, "text", role="user", at=earlier - timedelta(seconds=5)),
        _said(asking, "question", job=ask_job.id, at=earlier),
        _said(answered, "question", job=first.id, at=earlier),
        _said(answered, "text", role="user", at=later - timedelta(seconds=5)),
        _said(answered, "result", job=second.id, at=later),
    )
    body = await _home(c)
    receipts = [(f["thread_id"], f["at"]) for f in body["feed"] if f["kind"] == "delegate_done"]
    assert receipts == [(answered, later.isoformat().replace("+00:00", "Z"))]
    assert body["week"]["jobs_done"] == 1


async def test_needs_delegate_counts_open_questions(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    now = datetime.now(UTC)
    # only an open question
    asking = await _delegate_thread(app, owner, "Plan the offsite")
    ask_job = _job(owner, asking, delegate, "done", created=now, ended=now)
    await _add(app, ask_job)
    await _add(
        app,
        _said(asking, "text", role="user", at=now - timedelta(minutes=9)),
        _said(asking, "question", job=ask_job.id, at=now - timedelta(minutes=5)),
    )
    # an answered question is not open
    answered = await _delegate_thread(app, owner, "Answered")
    await _add(
        app,
        _said(answered, "question", at=now - timedelta(minutes=8)),
        _said(answered, "text", role="user", at=now - timedelta(minutes=7)),
    )
    (need,) = (await _home(c))["needs"]
    assert (need["kind"], need["count"], need["asks"], need["oks"], need["thread_id"]) == (
        "delegate",
        1,
        1,
        0,
        asking,
    )
    # an OK waiting too: one row, the newest of either
    waiting = await _delegate_thread(app, owner, "Waiting for OK")
    wait_job = _job(owner, waiting, delegate, "waiting", created=now)
    ok = _approval(owner, agent=delegate)
    ok.created_at = now - timedelta(minutes=1)
    await _add(app, wait_job, ok)
    await _add(
        app, AssistantStep(job_id=wait_job.id, seq=1, kind="tool", name="x", approval_id=ok.id)
    )
    (need,) = (await _home(c))["needs"]
    assert (need["count"], need["asks"], need["oks"], need["thread_id"]) == (2, 1, 1, waiting)
    # a newer question wins the link
    newer = await _delegate_thread(app, owner, "Newer")
    await _add(app, _said(newer, "question", at=now - timedelta(seconds=10)))
    (need,) = (await _home(c))["needs"]
    assert (need["count"], need["asks"], need["oks"], need["thread_id"]) == (3, 2, 1, newer)
    # only OKs: asks is 0
    c2, owner2 = await _user(app, "b@example.com")
    await _add(app, _approval(owner2, agent=await _assistant(app, owner2)))
    (need,) = (await _home(c2))["needs"]
    assert (need["count"], need["asks"], need["oks"]) == (1, 0, 1)


async def test_week_counts_a_delegate_task_that_finished_once_this_week(app):
    """A later reply that errored or asked doesn't take back a task already finished."""
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    errored, asked, only_asked = (
        await _delegate_thread(app, owner, "Errored later"),
        await _delegate_thread(app, owner, "Asked later"),
        await _delegate_thread(app, owner, "Only asked"),
    )
    now = datetime.now(UTC)
    earlier, later = now - timedelta(minutes=10), now - timedelta(minutes=2)
    asked_job = _job(owner, asked, delegate, "done", created=later, ended=later)
    only_job = _job(owner, only_asked, delegate, "done", created=later, ended=later)
    await _add(
        app,
        _job(owner, errored, delegate, "done", created=earlier, ended=earlier),
        _job(owner, errored, delegate, "error", created=later, ended=later),
        _job(owner, asked, delegate, "done", created=earlier, ended=earlier),
        asked_job,
        only_job,
    )
    await _add(
        app,
        _said(asked, "question", job=asked_job.id, at=later),
        _said(only_asked, "question", job=only_job.id, at=later),
    )
    assert (await _home(c))["week"]["jobs_done"] == 2


async def test_a_question_waits_on_the_person_for_seven_days(app):
    c, owner = await _user(app)
    await _assistant(app, owner)
    now = datetime.now(UTC)
    stale = await _delegate_thread(app, owner, "Asked long ago")
    await _add(app, _said(stale, "question", at=now - timedelta(days=7, minutes=1)))
    assert (await _home(c))["needs"] == []
    fresh = await _delegate_thread(app, owner, "Asked this week")
    await _add(app, _said(fresh, "question", at=now - timedelta(days=6, hours=23)))
    (need,) = (await _home(c))["needs"]
    assert (need["asks"], need["thread_id"]) == (1, fresh)


async def test_needs_delegate_ok_skips_an_archived_task(app):
    c, owner = await _user(app)
    delegate = await _assistant(app, owner)
    gone = await _delegate_thread(app, owner, "Archived")
    now = datetime.now(UTC)
    job = _job(owner, gone, delegate, "waiting", created=now)
    ok = _approval(owner, agent=delegate)
    await _add(app, job, ok)
    await _add(app, AssistantStep(job_id=job.id, seq=1, kind="tool", name="x", approval_id=ok.id))
    async with app.state.sessionmaker() as s:
        (await s.get(AssistantThread, gone)).archived_at = now
        await s.commit()
    (need,) = (await _home(c))["needs"]
    assert (need["oks"], need["thread_id"]) == (1, None)


async def test_feed_names_the_app_an_approval_was_decided_in(app):
    c, owner = await _user(app)
    agent = await _employee(app, owner, "Ava")
    now = datetime.now(UTC)
    in_app = _approval(owner, status="done", agent=agent, decided=now - timedelta(minutes=1))
    in_app.decided_via = "Billing app · Priya"
    here = _approval(owner, status="rejected", agent=agent, decided=now - timedelta(minutes=2))
    here.dedupe_key += "-here"
    await _add(app, in_app, here)
    feed = [f for f in (await _home(c))["feed"] if f["kind"].startswith("approval_")]
    assert [(f["kind"], f["decided_via"]) for f in feed] == [
        ("approval_approved", "Billing app · Priya"),
        ("approval_rejected", None),
    ]
