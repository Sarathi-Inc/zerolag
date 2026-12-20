"""Level 8 plan 2, Task 4: the watcher collects every run with the version that served it."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_employees import _employee, _owner
from test_generate_build import _login, _project

from zerolag.assistant.models import AssistantJob, AssistantStep
from zerolag.autonomy import collect, history, watcher
from zerolag.autonomy.models import AgentAutonomy, AgentRun
from zerolag.builder.models import Project
from zerolag.connections.models import Approval
from zerolag.feedback.models import FeedbackItem
from zerolag.runtime import activity
from zerolag.runtime.models import AgentRuntime

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=1)


def _raw(n: int, *, status="succeeded", minutes=None, model=None, tools=None) -> dict:
    return {
        "id": f"run_{n}",
        "created_at": (T0 + timedelta(minutes=n if minutes is None else minutes)).isoformat(),
        "status": status,
        "input": "Where is my order?",
        "output": "Shipped.",
        "model": model,
        "input_tokens": 1000,
        "output_tokens": 500,
        "latency_ms": 1500,
        "error": None,
        "conversation_id": None,
        "tool_calls": tools or [],
    }


class Runs:
    """A fake deployed agent's `GET /v1/runs`: newest first, `next_cursor` by position."""

    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.junk: list = []
        self.down = False
        self.reads = 0

    def page(self, params: dict) -> dict:
        rows = sorted(self.runs, key=lambda r: r["created_at"], reverse=True) + self.junk
        start = int(params.get("cursor") or 0)
        limit = int(params["limit"])
        chunk = rows[start : start + limit]
        more = start + limit < len(rows)
        return {"runs": chunk, "next_cursor": str(start + limit) if more else None}


@pytest.fixture
def fleet(monkeypatch):
    agents: dict[str, Runs] = {}

    async def deployed(app, pid):
        if pid not in agents:
            return None
        return activity._Source("deployed", pid, "key-" + pid, ["key-" + pid])

    async def read(app, src, path, params=None):
        fake = agents[src.container]
        assert path == "/v1/runs" and params["allUsers"] == "true"
        fake.reads += 1
        if fake.down:
            raise activity._Unreadable
        return 200, fake.page(params)

    monkeypatch.setattr(activity, "deployed_source", deployed)
    monkeypatch.setattr(activity, "_read", read)
    return agents


async def _agent(app, fleet) -> tuple[str, str, Runs]:
    _c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=oid,
                slug="a-" + pid[-8:].lower(),
                deployed_status="running",
                agent_key_hash="h",
            )
        )
        await s.commit()
    fleet[pid] = Runs()
    return pid, oid, fleet[pid]


async def _rows(app, pid) -> list[AgentRun]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(AgentRun).where(AgentRun.project_id == pid).order_by(AgentRun.created_at)
            )
        )


async def _mark(app, pid) -> str | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(AgentAutonomy.runs_mark).where(AgentAutonomy.project_id == pid)
        )


async def test_collect_counts_each_run_once(app, fleet, monkeypatch):
    monkeypatch.setattr(collect, "PAGE_LIMIT", 2)
    pid, _oid, agent = await _agent(app, fleet)
    model = app.state.catalog.models[0].id
    agent.runs = [_raw(n, model=model) for n in range(3)]
    agent.junk = [{"id": 5}, "junk", {"id": "run_x", "created_at": "not a time"}]
    assert await collect.collect(app, pid, NOW) == 3
    agent.runs.append(
        _raw(3, status="failed", tools=[{"name": "t", "ok": False, "cost_usd": 0.01}])
    )
    assert await collect.collect(app, pid, NOW) == 1  # the overlap re-reads run_2: not again
    assert await collect.collect(app, pid, NOW) == 0
    rows = await _rows(app, pid)
    assert [r.run_id for r in rows] == ["run_0", "run_1", "run_2", "run_3"]
    last = rows[-1]
    assert (last.failed, last.tool_errors, last.seconds) == (True, 1, 1.5)
    assert last.cost_usd is None  # an unknown model: no price
    assert rows[0].failed is False and rows[0].cost_usd is not None and rows[0].cost_usd > 0


async def test_collect_stops_at_the_mark_and_moves_it_forward(app, fleet, monkeypatch):
    monkeypatch.setattr(collect, "PAGE_LIMIT", 2)
    pid, _oid, agent = await _agent(app, fleet)
    agent.runs = [_raw(n) for n in range(4)]
    assert await collect.collect(app, pid, NOW) == 4
    mark = await _mark(app, pid)
    assert mark.endswith("|run_3")
    agent.runs.append(_raw(10))
    agent.reads = 0
    assert await collect.collect(app, pid, NOW) == 1
    # it stops one page past the mark (less the overlap): never the other two pages
    assert agent.reads == 2
    assert (await _mark(app, pid)).endswith("|run_10")
    # a run the agent reports from before the mark doesn't move it back
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
        row.runs_mark = collect._mark(T0 + timedelta(hours=5), "run_z")
        await s.commit()
    assert await collect.collect(app, pid, NOW) == 0
    assert (await _mark(app, pid)).endswith("|run_z")


async def test_runs_get_the_version_live_at_their_time(app, fleet):
    pid, oid, agent = await _agent(app, fleet)
    async with app.state.sessionmaker() as s:
        e1 = await history.record_live(s, pid, oid, 1, None, "owner")
        e1.at = T0
        e2 = await history.record_live(s, pid, oid, 2, None, "owner")
        e2.at = T0 + timedelta(minutes=30)
        await s.commit()
    agent.runs = [_raw(1, minutes=10), _raw(2, minutes=40)]
    assert await collect.collect(app, pid, NOW) == 2
    assert [(r.run_id, r.version_number) for r in await _rows(app, pid)] == [
        ("run_1", 1),
        ("run_2", 2),
    ]


async def test_unreachable_agent_is_skipped(app, fleet):
    pid, _oid, agent = await _agent(app, fleet)
    agent.runs = [_raw(1)]
    agent.down = True
    assert await collect.collect(app, pid, NOW) == 0
    assert await _mark(app, pid) is None
    # the tick goes on to the next agent without raising
    async with app.state.sessionmaker() as s:
        s.add(AgentAutonomy(project_id=pid, owner_id=_oid))
        await s.commit()
    await watcher.run_watch(app, NOW)
    assert await _rows(app, pid) == []
    agent.down = False
    await watcher.run_watch(app, NOW)
    assert [r.run_id for r in await _rows(app, pid)] == ["run_1"]


async def test_employee_jobs_become_runs(app):
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        started = T0
        job = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=oid,
            agent_id=pid,
            kind="employee",
            model="m",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
            status="error",
            spent_usd=Decimal("0.25"),
            active_seconds=12.0,
            created_at=started,
            ended_at=started + timedelta(minutes=5),
            version_number=None,
        )
        ok = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=oid,
            agent_id=pid,
            kind="employee",
            model="m",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
            status="done",
            created_at=started + timedelta(hours=1),
            ended_at=started + timedelta(hours=1, minutes=1),
            version_number=7,
        )
        running = AssistantJob(
            thread_id=employee.chat_thread_id,
            owner_id=oid,
            agent_id=pid,
            kind="employee",
            model="m",
            max_steps=5,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
            status="running",
        )
        s.add_all([job, ok, running])
        await s.flush()
        s.add(AssistantStep(job_id=job.id, seq=1, kind="tool", name="app_run", status="unknown"))
        s.add(AssistantStep(job_id=job.id, seq=2, kind="tool", name="app_run", status="done"))
        s.add(
            Approval(
                owner_id=oid,
                agent_id=pid,
                status="rejected",
                dedupe_key="d1",
                expires_at=started + timedelta(days=1),
                decided_at=started + timedelta(minutes=2),
            )
        )
        s.add(
            Approval(
                owner_id=oid,
                agent_id=pid,
                status="rejected",
                dedupe_key="d2",
                expires_at=started + timedelta(days=1),
                decided_at=started + timedelta(minutes=30),  # between the jobs
            )
        )
        # the version live then (activation wrote one "now"; this one is older)
        e = await history.record_live(s, pid, oid, 3, None, "owner")
        e.at = started - timedelta(days=1)
        await s.commit()
        job_id, ok_id = job.id, ok.id
    assert await collect.collect(app, pid, NOW) == 2
    assert await collect.collect(app, pid, NOW) == 0
    rows = {r.run_id: r for r in await _rows(app, pid)}
    assert set(rows) == {job_id, ok_id}
    bad = rows[job_id]
    assert (bad.failed, bad.tool_errors, bad.refused) == (True, 1, 1)
    assert (bad.cost_usd, bad.seconds, bad.version_number) == (0.25, 12.0, 3)
    good = rows[ok_id]
    assert (good.failed, good.refused, good.version_number) == (False, 0, 7)


async def test_window_stats_counts_thumbs_down_of_those_runs(app, fleet):
    pid, oid, _fake = await _agent(app, fleet)
    async with app.state.sessionmaker() as s:
        for n in range(4):
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=f"r{n}",
                    version_number=2 if n < 3 else 1,
                    created_at=T0 + timedelta(minutes=n),
                    failed=n == 0,
                    tool_errors=1,
                    cost_usd=0.1 * (n + 1),
                )
            )
        for n, (run, rating, source) in enumerate(
            [
                ("r0", "down", "caller"),
                ("r1", "down", "owner"),
                ("r1", "up", "caller"),
                ("r3", "down", "caller"),  # another version's run
                ("r2", "down", "rollback"),  # a rollback's own item doesn't count
                ("zz", "down", "caller"),  # no such run
            ]
        ):
            s.add(
                FeedbackItem(
                    project_id=pid,
                    owner_id=oid,
                    source=source,
                    agent_feedback_id=f"f{n}",
                    run_id=run,
                    rating=rating,
                    content_ciphertext="x",
                )
            )
        await s.commit()
        stats = await collect.window_stats(s, pid, 2, T0, None)
        assert (stats.runs, stats.failed, stats.thumbs_down, stats.tool_errors) == (3, 1, 2, 3)
        assert stats.mean_cost == pytest.approx(0.2)
        assert (await collect.window_stats(s, pid, 2, T0 + timedelta(minutes=1), None)).runs == 2
        assert (await collect.window_stats(s, pid, 2, None, T0 + timedelta(minutes=1))).runs == 1
        empty = await collect.window_stats(s, pid, 9, None, None)
        assert (empty.runs, empty.mean_cost) == (0, None)


async def test_thumbs_down_counts_runs_not_feedback_items(app, fleet):
    """Two runs each rated down by the owner and by callers stay two: below `COUNT_MIN`."""
    from zerolag.autonomy import watch

    pid, oid, _fake = await _agent(app, fleet)
    async with app.state.sessionmaker() as s:
        for n in range(2):
            s.add(AgentRun(project_id=pid, run_id=f"r{n}", version_number=2, created_at=T0))
        items = [("r0", "owner"), ("r0", "caller"), ("r0", "caller"), ("r1", "owner")]
        items += [("r1", "caller")]
        for n, (run, source) in enumerate(items):
            s.add(
                FeedbackItem(
                    project_id=pid,
                    owner_id=oid,
                    source=source,
                    agent_feedback_id=f"f{n}",
                    run_id=run,
                    rating="down",
                    content_ciphertext="x",
                )
            )
        await s.commit()
        stats = await collect.window_stats(s, pid, 2, T0, None)
    assert stats.thumbs_down == 2
    assert stats.thumbs_down < watch.COUNT_MIN


# --- plan 3 carry-overs -----------------------------------------------------------------------


def _job_row(employee, oid, pid, created, ended, status="done") -> AssistantJob:
    return AssistantJob(
        thread_id=employee.chat_thread_id,
        owner_id=oid,
        agent_id=pid,
        kind="employee",
        model="m",
        max_steps=5,
        max_usd=Decimal(1),
        max_seconds=60,
        input_json="x",
        status=status,
        created_at=created,
        ended_at=ended,
    )


async def test_declined_approval_counts_for_one_job(app):
    """Two jobs overlap; the declined action belongs to the one that started last of those
    running when it was declined."""
    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        first = _job_row(employee, oid, pid, T0, T0 + timedelta(minutes=10))
        second = _job_row(employee, oid, pid, T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
        s.add_all([first, second])
        s.add(
            Approval(
                owner_id=oid,
                agent_id=pid,
                status="rejected",
                dedupe_key="d1",
                expires_at=T0 + timedelta(days=1),
                decided_at=T0 + timedelta(minutes=7),
            )
        )
        await s.commit()
        first_id, second_id = first.id, second.id
    assert await collect.collect(app, pid, NOW) == 2
    rows = {r.run_id: r for r in await _rows(app, pid)}
    assert (rows[first_id].refused, rows[second_id].refused) == (0, 1)


async def test_many_runs_between_ticks_are_logged(app, fleet, monkeypatch, caplog):
    import logging

    monkeypatch.setattr(collect, "PAGE_LIMIT", 2)
    monkeypatch.setattr(collect, "MAX_PAGES", 2)
    pid, _oid, agent = await _agent(app, fleet)
    agent.runs = [_raw(n) for n in range(5)]  # more than 2 pages of 2
    with caplog.at_level(logging.WARNING, logger="zerolag.autonomy.collect"):
        assert await collect.collect(app, pid, NOW) == 4
    lines = [r.getMessage() for r in caplog.records if r.name == "zerolag.autonomy.collect"]
    assert len(lines) == 1 and pid in lines[0]

    # an AI employee's jobs: more than one tick takes
    caplog.clear()
    monkeypatch.setattr(collect, "JOBS_MAX", 3)
    oid = await _owner(app)
    employee = await _employee(app, oid)
    epid = employee.project_id
    async with app.state.sessionmaker() as s:
        for i in range(4):
            start = T0 + timedelta(minutes=i)
            s.add(_job_row(employee, oid, epid, start, start + timedelta(seconds=30)))
        await s.commit()
    with caplog.at_level(logging.WARNING, logger="zerolag.autonomy.collect"):
        assert await collect.collect(app, epid, NOW) == 3
        assert await collect.collect(app, epid, NOW) == 1  # the rest next tick
    lines = [r.getMessage() for r in caplog.records if r.name == "zerolag.autonomy.collect"]
    assert len(lines) == 1 and epid in lines[0]


async def test_a_collaborators_test_and_declined_cards_stay_out_of_the_owners_jobs(app):
    """A declined helper card isn't the agent's own refusal, and a collaborator's test job
    running meanwhile doesn't take the owner's declined action from the owner's job."""
    from zerolag.accounts.models import User
    from zerolag.assistant.models import AssistantThread

    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        helper = User(email="helper-refused@example.com", password_hash="x")
        s.add(helper)
        await s.flush()
        thread = AssistantThread(owner_id=oid, agent_id=pid, helper_user_id=helper.id)
        s.add(thread)
        await s.flush()
        mine = _job_row(employee, oid, pid, T0, T0 + timedelta(minutes=10))
        theirs = _job_row(employee, oid, pid, T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
        theirs.thread_id = thread.id
        theirs.actor_user_id = helper.id
        s.add_all([mine, theirs])
        for key, by, minute in (("owner", None, 7), ("helper", helper.id, 8)):
            s.add(
                Approval(
                    owner_id=oid,
                    agent_id=pid,
                    status="rejected",
                    dedupe_key=key,
                    requested_by=by,
                    expires_at=T0 + timedelta(days=1),
                    decided_at=T0 + timedelta(minutes=minute),
                )
            )
        await s.commit()
        assert await collect.refused_in(s, mine) == 1


# --- Level 9 plan 3: a send-back is feedback, kept as a bad run, but never a rollback reason ------


async def _sent_back(app, fleet) -> str:
    """Runs r0 (rated down by a send-back) and r1 (fine) of version 2."""
    pid, oid, _fake = await _agent(app, fleet)
    async with app.state.sessionmaker() as s:
        for n in range(2):
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=f"r{n}",
                    version_number=2,
                    created_at=NOW - timedelta(hours=n + 1),
                )
            )
        s.add(
            FeedbackItem(
                project_id=pid,
                owner_id=oid,
                source="handoff",
                origin="handoff",
                run_id="r0",
                rating="down",
                content_ciphertext="x",
            )
        )
        await s.commit()
    return pid


async def test_window_stats_leave_out_send_backs(app, fleet):
    pid = await _sent_back(app, fleet)
    async with app.state.sessionmaker() as s:
        assert (await collect.window_stats(s, pid, 2, None, None)).thumbs_down == 0


async def _member_runs(app, pid, oid, version, start, *, send_backs=0) -> None:
    """20 runs of `version` from `start`, the first `send_backs` of them sent back by a lead."""
    async with app.state.sessionmaker() as s:
        for n in range(20):
            run_id = f"v{version}_{start.timestamp():.0f}_{n}"
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=run_id,
                    version_number=version,
                    created_at=start + timedelta(minutes=n),
                )
            )
            if n < send_backs:
                s.add(
                    FeedbackItem(
                        project_id=pid,
                        owner_id=oid,
                        source="handoff",
                        origin="handoff",
                        run_id=run_id,
                        rating="down",
                        content_ciphertext="x",
                    )
                )
        await s.commit()


async def test_three_send_backs_neither_roll_back_nor_drift(app, fleet, monkeypatch):
    from types import SimpleNamespace

    from zerolag.autonomy import loop, watch

    pid, oid, _fake = await _agent(app, fleet)
    # a released member: v1's runs before, v2's after, three of v2's sent back by a lead
    released = NOW - timedelta(days=3)
    await _member_runs(app, pid, oid, 1, released - timedelta(days=2))
    await _member_runs(app, pid, oid, 2, released, send_backs=3)
    async with app.state.sessionmaker() as s:
        new = await collect.window_stats(s, pid, 2, released, None)
        base = await collect.window_stats(s, pid, 1, None, released)
    assert watch.verdict(new, base) is None

    # drift: v3 is live; a quiet week of its runs, then a week with three sent back
    async def current(db, project_id):
        return SimpleNamespace(number=3)

    monkeypatch.setattr(loop.versions_store, "current_version", current)
    await _member_runs(app, pid, oid, 3, NOW - timedelta(days=10))
    await _member_runs(app, pid, oid, 3, NOW - timedelta(days=3), send_backs=3)
    assert await loop._drifting(app, pid, NOW) is False


async def test_rollback_bad_runs_include_send_backs(app, fleet):
    from types import SimpleNamespace

    from zerolag.autonomy import watch

    pid = await _sent_back(app, fleet)
    async with app.state.sessionmaker() as s:
        owner = (await s.get(Project, pid)).owner_id
        window = SimpleNamespace(project_id=pid, owner_id=owner, version_number=2, started_at=T0)
        assert await watch._bad_runs(s, window) == ["r0"]


async def test_drift_bad_runs_include_send_backs(app, fleet):
    from zerolag.autonomy import loop

    pid = await _sent_back(app, fleet)
    async with app.state.sessionmaker() as s:
        owner = (await s.get(Project, pid)).owner_id
        assert await loop._bad_runs(s, pid, owner, 2, NOW) == ["r0"]


async def test_another_persons_declines_and_jobs_stay_out_of_a_persons_job(app):
    """On a shared AI employee, one person's declined card isn't another person's job's
    refusal, and another person's job running meanwhile doesn't take the owner's decline."""
    from zerolag.accounts.models import User

    oid = await _owner(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    async with app.state.sessionmaker() as s:
        rahul = User(email="rahul-refused@example.com", password_hash="x")
        s.add(rahul)
        await s.flush()
        mine = _job_row(employee, oid, pid, T0, T0 + timedelta(minutes=10))
        theirs = _job_row(employee, oid, pid, T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
        theirs.owner_id = rahul.id
        s.add_all([mine, theirs])
        for key, who, minute in (("owner", oid, 7), ("rahul", rahul.id, 12)):
            s.add(
                Approval(
                    owner_id=who,
                    agent_id=pid,
                    status="rejected",
                    dedupe_key=key,
                    expires_at=T0 + timedelta(days=1),
                    decided_at=T0 + timedelta(minutes=minute),
                )
            )
        await s.commit()
        assert await collect.refused_in(s, mine) == 1  # the owner's, not Rahul's
        assert await collect.refused_in(s, theirs) == 1  # Rahul's own, not the owner's
