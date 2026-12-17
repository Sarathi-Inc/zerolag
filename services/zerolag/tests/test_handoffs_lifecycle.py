"""Level 9 plan 1, Task 7: stopping a task stops its whole chain, a resuming waiter respects the
owner's running slots, the root's budget binds every job in the chain, and orphaned hand-offs
are swept."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from assistant_jobs_support import KIND as TEST_KIND
from assistant_jobs_support import FakeTools, ScriptedModel
from assistant_jobs_support import use as tuse
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, use
from test_handoffs_employee import _filler_jobs, _row, _setup
from test_handoffs_members import _employee, _user

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.config import Settings
from zerolag.connections.models import Approval
from zerolag.handoffs import lifecycle, members, to_employee
from zerolag.handoffs.models import Handoff
from zerolag.tools.models import ToolEvent

DBOS_DB = side_db("zerolag_dbos_test_handoffs_lifecycle")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
REQUEST = "Find the three newest leads and summarise them for me"


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
        }
    )


@pytest.fixture
def tools(tmp_path: Path) -> FakeTools:
    fake = FakeTools(tmp_path / "runs.log")
    fake.register()
    return fake


@pytest_asyncio.fixture
async def running(app, tools) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


# --- helpers ---------------------------------------------------------------------------------


class Gated:
    """A model whose callee turns block until `gate` is set; `route(messages, tools)` picks
    each reply."""

    def __init__(self, app, route) -> None:
        self.gate = asyncio.Event()
        self.route = route
        self.seen: list[list] = []
        app.state.assistant_model_caller = self.caller

    def caller(self, app, plaintext: str):
        async def call(model, system, messages, tools, max_tokens):
            self.seen.append(json.loads(json.dumps(messages)))
            reply = self.route(messages, tools)
            if reply is None:  # a blocked turn
                await self.gate.wait()
                reply = [use("final_answer", {"text": "Late answer."}, 7)]
            return jobs.ModelReply(reply, Decimal(0))

        return call


def _handoff_first(messages: list) -> bool:
    return "another of the owner's agents" in json.dumps(messages[0]["content"])


def _turns(messages: list) -> int:
    return sum(1 for m in messages if m["role"] == "assistant")


async def _until(predicate, timeout: float = 15.0, what: str = "condition"):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        assert loop.time() < end, f"timed out waiting for {what}"
        await asyncio.sleep(0.05)


async def _job(app, job_id: str) -> AssistantJob:
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, job_id)
    assert job is not None
    return job


async def _ended(app, job_id: str) -> AssistantJob:
    async def check():
        job = await _job(app, job_id)
        return job if job.status in ("done", "error", "stopped") else None

    return await _until(check, what=f"job {job_id} to end")


async def _handoffs(app, **where) -> list[Handoff]:
    async with app.state.sessionmaker() as db:
        stmt = select(Handoff).order_by(Handoff.created_at)
        for k, v in where.items():
            stmt = stmt.where(getattr(Handoff, k) == v)
        return list((await db.scalars(stmt)).all())


async def _callee_running(app, ctx) -> tuple[Gated, str]:
    """A hand-off from `ctx`'s job whose callee's model is blocked mid-turn."""
    model = Gated(app, lambda messages, tools: None)
    pos_ctx, pos, member = ctx
    out = await to_employee.start(
        pos_ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None
    )
    ref = out.wait.ref

    async def started():
        row = await _row(app, ref)
        return row if row.status == "running" else None

    await _until(started, what="the hand-off to start")
    await _until(lambda: _seen(model), what="the callee's model turn")
    return model, ref


async def _seen(model: Gated) -> bool:
    return bool(model.seen)


async def _stop_requested(app, job_id: str) -> bool:
    return bool((await _job(app, job_id)).stop_requested)


# --- stopping the chain ----------------------------------------------------------------------


async def test_stop_root_stops_chain(running):
    """Root (Delegate) → employee A (waiting, with a pending approval) → employee B (running):
    stopping the root ends A and B `stopped`, A's approval expires, both hand-offs stop."""
    app = running
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        a = await _employee(db, owner, "A")
        b = await _employee(db, owner, "B")
        await members.set_can_ask(db, owner.id, a, [b])
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.commit()

    def ask_tool(tools: list[dict], job_text: str) -> str:
        return next(t["name"] for t in tools if t["description"].endswith(job_text))

    def route(messages, tools):
        if not _handoff_first(messages):  # the root, Delegate
            if _turns(messages) == 0:
                return [PLAN, use(ask_tool(tools, "A job"), {"request": "Do your part."}, 1)]
            return [use("final_answer", {"text": "Done."}, 9)]
        if any(t["name"].startswith("ask_") and t["name"] != "ask_person" for t in tools):
            if _turns(messages) == 0:  # A asks B
                return [PLAN, use(ask_tool(tools, "B job"), {"request": "Do the detail."}, 2)]
            return [use("final_answer", {"text": "A's answer."}, 8)]
        return None  # B: blocked mid-turn

    model = Gated(app, route)
    root_id = await jobs.start_job(
        app,
        owner_id=owner.id,
        thread_id=thread.id,
        kind=brain.KIND,
        messages=[{"role": "user", "content": "Get it done."}],
    )

    async def two_running():
        rows = await _handoffs(app, root_job_id=root_id)
        return rows if len(rows) == 2 and all(r.status == "running" for r in rows) else None

    first, second = await _until(two_running, what="both hand-offs to run")
    assert (first.callee_project_id, second.callee_project_id) == (a, b)
    a_job, b_job = first.job_id, second.job_id

    async def a_waiting():
        return (await _job(app, a_job)).status == "waiting"

    await _until(a_waiting, what="A to wait on B")
    # A holds a pending approval (found through its job's tokens when it stops).
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, a_job)
        approval = Approval(
            owner_id=owner.id,
            agent_id=a,
            token_id=job.token_id,
            summary="Send it",
            status="pending",
            dedupe_key="k-a",
            expires_at=jobs._now() + timedelta(days=1),
        )
        db.add(approval)
        db.add(
            ToolEvent(
                owner_id=owner.id,
                agent_id=a,
                token_id=job.token_id,
                tool="app_run",
                run_id=a_job,
                status="ok",
                cost_usd=Decimal(0),
                latency_ms=0,
            )
        )
        await db.commit()
        approval_id = approval.id
    assert (await _job(app, b_job)).status == "running"

    async with app.state.sessionmaker() as db:
        assert await jobs.request_stop(db, owner.id, root_id)
        await db.commit()
    await _until(lambda: _stop_requested(app, b_job), what="B to be asked to stop")
    model.gate.set()  # B's turn returns; its next boundary stops it

    for job_id in (root_id, a_job, b_job):
        assert (await _ended(app, job_id)).status == "stopped", job_id

    async def rows_stopped():
        rows = await _handoffs(app, root_job_id=root_id)
        return all(r.status == "stopped" for r in rows)

    await _until(rows_stopped, what="both hand-offs to stop")
    async with app.state.sessionmaker() as db:
        assert (await db.get(Approval, approval_id)).status == "expired"


async def test_queued_handoff_stopped_with_caller(running):
    app = running
    ctx, pos, member = await _setup(app)
    fillers = await _filler_jobs(app, ctx, 2)  # with the caller's own job: 3 running
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    ref = out.wait.ref
    assert (await _row(app, ref)).status == "queued"
    await jobs._end(app, ctx.job_id, "stopped", None)
    row = await _row(app, ref)
    assert row.status == "stopped" and row.job_id is None and row.ended_at is not None
    stored = jobs.unseal(row.result_json, app.state.settings)
    assert stored == {"error": f"{member.name} couldn't finish: it was stopped"}
    # A slot frees: nothing starts for the stopped hand-off.
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == fillers[0]).values(status="done")
        )
        await db.commit()
    assert await to_employee.try_start(app, ref) is False
    async with app.state.sessionmaker() as db:
        started = await db.scalar(select(AssistantJob.id).where(AssistantJob.handoff_id == ref))
    assert started is None


async def test_error_end_also_stops_children(running):
    app = running
    setup = await _setup(app)
    model, ref = await _callee_running(app, setup)
    ctx = setup[0]
    callee = (await _row(app, ref)).job_id
    await jobs._end(app, ctx.job_id, "error", jobs.FAILED)
    assert await _stop_requested(app, callee)
    model.gate.set()
    assert (await _ended(app, callee)).status == "stopped"

    async def row_stopped():
        return (await _row(app, ref)).status == "stopped"

    await _until(row_stopped, what="the hand-off to stop")


async def test_done_caller_leaves_children_alone(running):
    """Only a stopped or failed caller stops its chain."""
    app = running
    setup = await _setup(app)
    model, ref = await _callee_running(app, setup)
    callee = (await _row(app, ref)).job_id
    await lifecycle.on_job_event(setup[0].job_id, {"kind": "status", "status": "done"})
    await lifecycle.on_job_event(setup[0].job_id, {"kind": "tool_call", "name": "x", "seq": 1})
    assert not await _stop_requested(app, callee)
    model.gate.set()
    assert (await _ended(app, callee)).status == "done"


# --- resuming within the running slots -------------------------------------------------------


async def test_resume_waits_for_slot(running, tools):
    app = running

    def script(turn, messages):
        if turn == 0:
            return [tuse("wait_for", {"ref": "slot"})]
        return [tuse("final_answer", {"text": "ok"}, 1)]

    model = ScriptedModel(script)
    app.state.assistant_model_caller = model.caller
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.commit()
    tools.waiting["slot"] = 10**9  # held until the test releases it
    job_id = await jobs.start_job(
        app,
        owner_id=owner.id,
        thread_id=thread.id,
        kind=TEST_KIND,
        messages=[{"role": "user", "content": "do the job"}],
    )

    async def waiting():
        return (await _job(app, job_id)).status == "waiting"

    await _until(waiting, what="the job to wait")
    delegate = await _delegate_id(app, owner.id)
    ctx = jobs.JobContext(app, job_id, owner.id, thread.id, delegate, TEST_KIND)
    fillers = await _filler_jobs(app, ctx, 3)  # all 3 running slots taken
    tools.waiting.pop("slot")
    tools.released.add("slot")  # its result is ready now
    await asyncio.sleep(0.5)  # several polls
    job = await _job(app, job_id)
    assert job.status == "waiting"
    async with app.state.sessionmaker() as db:
        step = await db.scalar(
            select(AssistantStep).where(AssistantStep.job_id == job_id, AssistantStep.seq == 1)
        )
    body = jobs.unseal(step.body_json, app.state.settings)
    assert body["held"] == {"ok": True, "waited": "slot"}
    assert body["flag"] == "wait"
    tools.released.discard("slot")  # the waiter isn't asked again: the stored result is used
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == fillers[0]).values(status="done")
        )
        await db.commit()
    job = await _ended(app, job_id)
    assert job.status == "done", job.error
    last = model.seen[-1]
    results = [
        b["content"]
        for m in last
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
        if b.get("type") == "tool_result"
    ]
    assert len(results) == 1 and '"waited": "slot"' in results[0]


async def test_outside_resume_waits_for_outside_slot(running, tools):
    """An outside job resumes only within the outside slots (2 of the 3)."""
    app = running
    model = ScriptedModel(
        lambda turn, m: (
            [tuse("wait_for", {"ref": "out"})]
            if turn == 0
            else [tuse("final_answer", {"text": "ok"}, 1)]
        )
    )
    app.state.assistant_model_caller = model.caller
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        await db.commit()
    tools.waiting["out"] = 10**9
    job_id = await _outside_test_job(app, owner.id)

    async def waiting():
        return (await _job(app, job_id)).status == "waiting"

    await _until(waiting, what="the outside job to wait")
    job = await _job(app, job_id)
    ctx = jobs.JobContext(app, job_id, owner.id, job.thread_id, job.agent_id, TEST_KIND)
    fillers = await _filler_jobs(app, ctx, 2)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id.in_(fillers)).values(outside=True)
        )
        await db.commit()
    tools.waiting.pop("out")
    tools.released.add("out")
    await asyncio.sleep(0.5)
    assert (await _job(app, job_id)).status == "waiting"  # 2 outside running: no slot
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == fillers[0]).values(status="done")
        )
        await db.commit()
    assert (await _ended(app, job_id)).status == "done"


async def _outside_test_job(app, owner_id: str) -> str:
    """An outside `test` job: Delegate's outside jobs must be kind `assistant`, so this one is
    made as an ordinary job and then marked outside (the slot rule reads the flag)."""
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=owner_id)
        db.add(thread)
        await db.commit()
    job_id = await jobs.start_job(
        app,
        owner_id=owner_id,
        thread_id=thread.id,
        kind=TEST_KIND,
        messages=[{"role": "user", "content": "do the job"}],
    )
    async with app.state.sessionmaker() as db:
        await db.execute(update(AssistantJob).where(AssistantJob.id == job_id).values(outside=True))
        await db.commit()
    return job_id


async def _delegate_id(app, owner_id: str) -> str:
    async with app.state.sessionmaker() as db:
        agent_id = (await ensure_identity(db, owner_id)).agent_id
        await db.commit()
    return agent_id


# --- one budget binds the chain --------------------------------------------------------------


async def _chain_with_spend(app, root_spent: str, handoff_spent: str, email: str) -> str:
    ctx, _pos, member = await _setup(app, max_usd="1.00", spent=root_spent, email=email)
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=ctx.owner_id, agent_id=member.project_id, handoff=True)
        db.add(thread)
        await db.flush()
        row = Handoff(
            owner_id=ctx.owner_id,
            root_job_id=ctx.job_id,
            caller_job_id=ctx.job_id,
            caller_seq=1,
            caller_agent_id=ctx.agent_id,
            callee_project_id=member.project_id,
            callee_kind="employee",
            depth=1,
            chain=[ctx.agent_id, member.project_id],
            thread_id=thread.id,
            status="done",
            input_json=jobs.seal({"request": "x"}, app.state.settings),
        )
        db.add(row)
        await db.flush()
        db.add(
            AssistantJob(
                thread_id=thread.id,
                owner_id=ctx.owner_id,
                agent_id=member.project_id,
                kind="employee",
                model="m",
                status="done",
                max_steps=10,
                max_usd=Decimal("0.95"),
                spent_usd=Decimal(handoff_spent),
                max_seconds=600,
                input_json="x",
                handoff_id=row.id,
            )
        )
        await db.commit()
    return ctx.job_id


async def test_root_budget_includes_handoffs(running):
    app = running
    root = await _chain_with_spend(app, "0.05", "0.95", "one@example.com")
    assert await jobs.boundary(root) == ["error", jobs.SPEND_LIMIT]
    # 0.05 left: the root goes on.
    root = await _chain_with_spend(app, "0", "0.95", "two@example.com")
    assert await jobs.boundary(root) is None


async def test_handoff_job_bound_by_root_budget(running):
    """A hand-off job ends when the chain's budget is used up, even under its own limit."""
    app = running
    setup = await _setup(app, max_usd="1.00", spent="0")
    model, ref = await _callee_running(app, setup)
    callee = (await _row(app, ref)).job_id
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob)
            .where(AssistantJob.id == setup[0].job_id)
            .values(spent_usd=Decimal("1.00"))
        )
        await db.commit()
    assert await jobs.boundary(callee) == ["error", jobs.SPEND_LIMIT]
    model.gate.set()
    assert (await _ended(app, callee)).status == "error"


async def _handoff_job(app, ctx, member, *, caller: str, depth: int, status: str, spent: str):
    """A hand-off row from `caller` under ctx's root, and its job (spent `spent`)."""
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=ctx.owner_id, agent_id=member.project_id, handoff=True)
        db.add(thread)
        await db.flush()
        row = Handoff(
            owner_id=ctx.owner_id,
            root_job_id=ctx.job_id,
            caller_job_id=caller,
            caller_seq=1,
            caller_agent_id=ctx.agent_id,
            callee_project_id=member.project_id,
            callee_kind="employee",
            depth=depth,
            chain=[ctx.agent_id, member.project_id],
            thread_id=thread.id,
            status="running" if status == "running" else "done",
            input_json=jobs.seal({"request": "x"}, app.state.settings),
        )
        db.add(row)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=ctx.owner_id,
            agent_id=member.project_id,
            kind="employee",
            model="m",
            status=status,
            max_steps=10,
            max_usd=Decimal("0.90"),
            spent_usd=Decimal(spent),
            max_seconds=600,
            input_json="x",
            handoff_id=row.id,
        )
        db.add(job)
        await db.commit()
    return job.id


async def test_depth_two_spend_leaves_the_root_its_reserve(running):
    """$1 root, $0.10 reserve: A (cap $0.90) spends $0.10 and asks B, which spends $0.80.
    A ends once only the reserve is left, so the root can still finish with what it has."""
    app = running
    ctx, _pos, member = await _setup(app, max_usd="1.00", spent="0", email="deep@example.com")
    a = await _handoff_job(
        app, ctx, member, caller=ctx.job_id, depth=1, status="running", spent="0.10"
    )
    await _handoff_job(app, ctx, member, caller=a, depth=2, status="done", spent="0.80")
    assert await jobs.boundary(a) == ["error", jobs.SPEND_LIMIT]
    assert await jobs.boundary(ctx.job_id) is None  # the root keeps its reserve


async def test_job_without_handoffs_unchanged(running):
    app = running
    ctx, _pos, _member = await _setup(app, max_usd="1.00", spent="0.99")
    assert await jobs.boundary(ctx.job_id) is None


# --- the orphan sweep ------------------------------------------------------------------------


async def _queued(app, email: str = "o@example.com"):
    ctx, pos, member = await _setup(app, email=email)
    await _filler_jobs(app, ctx, 2)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    assert (await _row(app, out.wait.ref)).status == "queued"
    return ctx, out.wait.ref


async def _caller_step(app, ctx, ref: str, *, flag: str, seq: int | None = None) -> None:
    row = await _row(app, ref)
    body = {"input": {"request": REQUEST}, "result": {}, "flag": flag}
    body["wait"] = {"kind": "handoff", "ref": ref, "max_seconds": 60}
    async with app.state.sessionmaker() as db:
        db.add(
            AssistantStep(
                job_id=ctx.job_id,
                seq=seq if seq is not None else row.caller_seq,
                kind="tool",
                name="ask_x",
                tool_use_id="tu",
                status="done",
                body_json=jobs.seal(body, app.state.settings),
            )
        )
        await db.commit()


async def test_orphan_queued_is_stopped(running):
    app = running
    # The caller is no longer active.
    ctx, ref = await _queued(app)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == ctx.job_id).values(status="error")
        )
        await db.commit()
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, ref)).status == "stopped"
    # The caller is active, but its step isn't waiting on this hand-off (a crash cut it off).
    ctx, ref = await _queued(app, "two@example.com")
    await _caller_step(app, ctx, ref, flag="next")
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, ref)).status == "stopped"
    # Still waited on: left alone.
    ctx, ref = await _queued(app, "three@example.com")
    await _caller_step(app, ctx, ref, flag="wait")
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, ref)).status == "queued"


async def test_timed_out_wait_stops_queued(running):
    """A caller whose wait on a queued hand-off timed out moved on: the hand-off stops."""
    app = running
    ctx, ref = await _queued(app)
    row = await _row(app, ref)
    body = {
        "input": {"request": REQUEST},
        "result": {"ok": False, "error": jobs.WAIT_TIMED_OUT},
        "flag": "next",
        "wait": {"kind": "handoff", "ref": ref, "max_seconds": 1},
    }
    async with app.state.sessionmaker() as db:
        db.add(
            AssistantStep(
                job_id=ctx.job_id,
                seq=row.caller_seq,
                kind="tool",
                name="ask_x",
                tool_use_id="tu",
                status="done",
                body_json=jobs.seal(body, app.state.settings),
            )
        )
        await db.commit()
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, ref)).status == "stopped"


async def test_orphan_running_is_stopped(running):
    app = running
    setup = await _setup(app)
    model, ref = await _callee_running(app, setup)
    callee = (await _row(app, ref)).job_id
    await _caller_step(app, setup[0], ref, flag="wait")
    await lifecycle.sweep(app, jobs._now())
    assert not await _stop_requested(app, callee)  # waited on: left alone
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == setup[0].job_id).values(status="done")
        )
        await db.commit()
    await lifecycle.sweep(app, jobs._now())
    assert await _stop_requested(app, callee)
    model.gate.set()
    assert (await _ended(app, callee)).status == "stopped"

    async def row_stopped():
        return (await _row(app, ref)).status == "stopped"

    await _until(row_stopped, what="the hand-off to stop")


async def test_sweep_settles_running_row_whose_job_ended(running):
    app = running
    setup = await _setup(app)
    model, ref = await _callee_running(app, setup)
    callee = (await _row(app, ref)).job_id
    model.gate.set()
    assert (await _ended(app, callee)).status == "done"
    async with app.state.sessionmaker() as db:  # the caller never polled it again
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == setup[0].job_id).values(status="error")
        )
        await db.execute(
            update(Handoff).where(Handoff.id == ref).values(status="running", ended_at=None)
        )
        await db.commit()
    await lifecycle.sweep(app, jobs._now())
    row = await _row(app, ref)
    assert row.status == "done" and row.ended_at is not None


def test_sweep_is_a_registered_tick():
    assert jobs._TICKS[lifecycle.TICK] == ("* * * * *", lifecycle.sweep)


# --- an agent hand-off in flight is not an orphan --------------------------------------------


async def _agent_row(app, ctx, *, started_ago: float, step: str | None) -> str:
    """A `running` agent hand-off from `ctx`'s job (no job of its own, as during the call),
    and the caller's step in state `step` (None: no step)."""
    async with app.state.sessionmaker() as db:
        row = Handoff(
            owner_id=ctx.owner_id,
            root_job_id=ctx.job_id,
            caller_job_id=ctx.job_id,
            caller_seq=3,
            caller_agent_id=ctx.agent_id,
            callee_project_id=(await _row_member(db, ctx)),
            callee_kind="agent",
            depth=1,
            chain=[ctx.agent_id],
            status="running",
            input_json=jobs.seal({"request": "x"}, app.state.settings),
            started_at=jobs._now() - timedelta(seconds=started_ago),
        )
        db.add(row)
        if step is not None:
            db.add(
                AssistantStep(
                    job_id=ctx.job_id,
                    seq=3,
                    kind="tool",
                    name="ask_x",
                    tool_use_id="tu",
                    status=step,
                    body_json=jobs.seal({"input": {"request": "x"}}, app.state.settings),
                )
            )
        await db.commit()
        return row.id


async def _row_member(db, ctx) -> str:
    from zerolag.builder.models import Project

    return await db.scalar(
        select(Project.id).where(Project.owner_id == ctx.owner_id, Project.kind != "assistant")
    )


async def test_sweep_leaves_an_agent_call_in_flight(running):
    app = running
    ctx, _pos, _member = await _setup(app)
    ref = await _agent_row(app, ctx, started_ago=30, step="started")
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, ref)).status == "running"


async def test_sweep_ends_an_orphaned_agent_call(running):
    app = running
    # Overdue: older than the agent timeout and a minute.
    ctx, _pos, _member = await _setup(app, email="one@example.com")
    overdue = await _agent_row(app, ctx, started_ago=lifecycle.AGENT_TIMEOUT_S + 61, step="started")
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, overdue)).status == "stopped"
    # The caller job ended.
    ctx, _pos, _member = await _setup(app, email="two@example.com")
    gone = await _agent_row(app, ctx, started_ago=10, step="started")
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == ctx.job_id).values(status="error")
        )
        await db.commit()
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, gone)).status == "stopped"
    # The caller moved on from that step (a crash marked it unknown).
    ctx, _pos, _member = await _setup(app, email="three@example.com")
    moved = await _agent_row(app, ctx, started_ago=10, step="unknown")
    await lifecycle.sweep(app, jobs._now())
    assert (await _row(app, moved)).status == "stopped"


# --- a member paused mid-task ----------------------------------------------------------------


async def test_paused_member_stops_its_handoff_work(running):
    """Pausing an AI employee stops the jobs it runs for hand-offs (the caller gets
    "stopped") and its queued hand-offs; its routine runs carry on."""
    from test_handoffs_members import _signup

    from zerolag.employees.models import Employee
    from zerolag.ids import new_id

    app = running
    c, owner = await _signup(app, "pause@example.com")
    async with app.state.sessionmaker() as db:
        writer = await _employee(db, owner, "Writer")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.flush()
        caller = AssistantJob(
            thread_id=thread.id,
            owner_id=owner.id,
            agent_id=delegate,
            kind="assistant",
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json="x",
        )
        routine_thread = AssistantThread(
            owner_id=owner.id, agent_id=writer, routine_id=new_id("rtn")
        )
        db.add_all([caller, routine_thread])
        await db.flush()
        routine_job = AssistantJob(
            thread_id=routine_thread.id,
            owner_id=owner.id,
            agent_id=writer,
            kind="employee",
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json="x",
        )
        db.add(routine_job)
        await db.commit()
        from zerolag.handoffs import chain

        pos = await chain.position_of(db, caller)
        member = next(m for m in await members.members_for(db, owner.id, None) if m.ready)
        employee_id = await db.scalar(select(Employee.id).where(Employee.project_id == writer))
    ctx = jobs.JobContext(app, caller.id, owner.id, thread.id, delegate, "assistant", False)
    model, ref = await _callee_running(app, (ctx, pos, member))
    callee = (await _row(app, ref)).job_id
    # A second hand-off waits queued: the caller, the routine run and the callee hold the
    # owner's 3 running slots.
    queued = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    assert (await _row(app, queued.wait.ref)).status == "queued"
    try:
        r = await c.post(f"/api/employees/{employee_id}/pause", json={})
        assert r.status_code == 200, r.text
    finally:
        await c.aclose()
    assert await _stop_requested(app, callee)
    assert not await _stop_requested(app, routine_job.id)  # its own work finishes
    assert (await _row(app, queued.wait.ref)).status == "stopped"
    model.gate.set()
    assert (await _ended(app, callee)).status == "stopped"

    async def answered():
        return await to_employee.outcome(ctx, ref)

    result = await _until(answered, what="the caller's answer")
    assert result == {
        "ok": False,
        "handoff_id": ref,
        "error": f"{member.name} couldn't finish: it was stopped",
    }


async def test_a_start_racing_a_pause_is_stopped(running, monkeypatch):
    """A hand-off whose job starts while its member is being paused (the pause's scan missed
    it, and the pause commits before the start finishes) has its new job stopped."""
    from zerolag.employees.models import Employee

    app = running
    Gated(app, lambda messages, tools: None)
    ctx, pos, member = await _setup(app, email="race@example.com")
    real = jobs.start_job

    async def start_then_pause(*args, **kwargs):
        job_id = await real(*args, **kwargs)
        async with app.state.sessionmaker() as db:  # the pause commits now
            await db.execute(
                update(Employee)
                .where(Employee.project_id == member.project_id)
                .values(status="paused")
            )
            await db.commit()
        return job_id

    monkeypatch.setattr(jobs, "start_job", start_then_pause)
    out = await to_employee.start(ctx, pos, member, REQUEST, send_back_of=None, what_to_fix=None)
    row = await _row(app, out.wait.ref)
    assert row.job_id is not None
    assert await _stop_requested(app, row.job_id)


async def test_pause_stops_a_handoff_job_that_starts_during_it(running, monkeypatch):
    """A hand-off job committed after the pause's own scan is stopped by its second pass,
    run after the pause commits."""
    from zerolag.employees import routes as employee_routes
    from zerolag.employees.models import Employee

    app = running
    ctx, _pos, member = await _setup(app, email="late@example.com")
    real = lifecycle.stop_member
    late: list[str] = []

    async def scan_then_start(db, owner_id, project_id, settings):
        await real(db, owner_id, project_id, settings)
        if not late:  # a start slips in after the first scan
            late.append(
                await _handoff_job(
                    app, ctx, member, caller=ctx.job_id, depth=1, status="running", spent="0"
                )
            )

    monkeypatch.setattr(lifecycle, "stop_member", scan_then_start)
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, ctx.owner_id)
        employee_id = await db.scalar(
            select(Employee.id).where(Employee.project_id == member.project_id)
        )
        await employee_routes._set_status(db, owner, employee_id, "paused", app.state.settings)
    assert late and await _stop_requested(app, late[0])
