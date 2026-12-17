"""Level 9 plan 1, Task 8: the trace of a task's hand-offs (`GET /api/handoffs/trace/{job}`),
and approval cards that show the chain that asked."""

from datetime import timedelta
from decimal import Decimal

from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, update
from test_handoffs_members import _agent, _employee, _signup, _user

from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.connections import approvals as svc
from zerolag.connections.approvals import ItemIn
from zerolag.connections.models import Approval
from zerolag.employees.models import Employee
from zerolag.handoffs import trace
from zerolag.handoffs.models import Handoff
from zerolag.ids import new_id
from zerolag.proxy.tokens import issue_token

SEND = "GMAIL_SEND_EMAIL"


def _key(app) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": key})


async def rename(db, project_id: str, name: str) -> None:
    """An AI employee's shown name is its chat thread's title."""
    chat = await db.scalar(select(Employee.chat_thread_id).where(Employee.project_id == project_id))
    await db.execute(update(AssistantThread).where(AssistantThread.id == chat).values(title=name))


async def _job(db, owner_id, thread_id, agent_id, kind, **kw) -> AssistantJob:
    job = AssistantJob(
        thread_id=thread_id,
        owner_id=owner_id,
        agent_id=agent_id,
        kind=kind,
        model="m",
        max_steps=10,
        max_usd=Decimal(1),
        max_seconds=600,
        input_json="x",
        **kw,
    )
    db.add(job)
    await db.flush()
    return job


async def _handoff(db, settings, root, caller, callee, kind, depth, chain, **kw) -> Handoff:
    row = Handoff(
        owner_id=root.owner_id,
        root_job_id=root.id,
        caller_job_id=caller.id,
        caller_seq=1,
        caller_agent_id=caller.agent_id,
        callee_project_id=callee,
        callee_kind=kind,
        depth=depth,
        chain=chain,
        input_json=jobs.seal({"request": kw.pop("request", "x")}, settings),
        **kw,
    )
    db.add(row)
    await db.flush()
    return row


async def _world(app, owner):
    """Delegate (root) → Sales (employee) → Drafter (agent); Sales then sent back once."""
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        sales = await _employee(db, owner, "Sales")
        await rename(db, sales, "Sales")
        drafter = await _agent(db, owner, "chat", "running", "Drafter")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.flush()
        root = await _job(db, owner.id, thread.id, delegate, "assistant", spent_usd=Decimal("0.03"))
        hthread = AssistantThread(owner_id=owner.id, agent_id=sales, handoff=True)
        db.add(hthread)
        await db.flush()
        long_request = "Find the leads. " * 30
        h1 = await _handoff(
            db,
            settings,
            root,
            root,
            sales,
            "employee",
            1,
            [delegate, sales],
            request=long_request,
            status="done",
            cost_usd=Decimal("0.10"),
            thread_id=hthread.id,
            ended_at=jobs._now(),
        )
        sales_job = await _job(
            db,
            owner.id,
            hthread.id,
            sales,
            "employee",
            handoff_id=h1.id,
            status="done",
            spent_usd=Decimal("0.10"),
        )
        h1.job_id = sales_job.id
        h2 = await _handoff(
            db,
            settings,
            root,
            sales_job,
            drafter,
            "agent",
            2,
            [delegate, sales, drafter],
            status="done",
            cost_usd=Decimal("0.02"),
        )
        h3 = await _handoff(
            db,
            settings,
            root,
            root,
            sales,
            "employee",
            1,
            [delegate, sales],
            status="running",
            send_back_of=h1.id,
            thread_id=hthread.id,
        )
        again = await _job(
            db,
            owner.id,
            hthread.id,
            sales,
            "employee",
            handoff_id=h3.id,
            spent_usd=Decimal("0.04"),
        )
        h3.job_id = again.id
        # The first Sales job waited on an approval (a step that recorded it).
        approval = Approval(
            owner_id=owner.id,
            agent_id=sales,
            summary="Send it",
            status="approved",
            dedupe_key="k",
            expires_at=jobs._now() + timedelta(days=1),
        )
        db.add(approval)
        await db.flush()
        db.add(
            AssistantStep(
                job_id=sales_job.id,
                seq=1,
                kind="tool",
                name="app_run",
                tool_use_id="t",
                status="done",
                approval_id=approval.id,
            )
        )
        await db.commit()
    return root, sales_job, (h1, h2, h3), long_request


async def test_trace_tree_and_costs(app):
    _key(app)
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        await db.commit()
    root, _sales_job, (h1, h2, h3), long_request = await _world(app, owner)
    async with app.state.sessionmaker() as db:
        found = await trace.trace(db, owner.id, root.id, settings=app.state.settings)
    assert found["root"] == {
        "job_id": root.id,
        "agent": "Delegate",
        "status": "running",
        "spent_usd": "0.030000",
    }
    rows = found["handoffs"]
    assert [r["id"] for r in rows] == [h1.id, h2.id, h3.id]
    first, second, third = rows
    assert first == {
        "id": h1.id,
        "parent_handoff_id": None,
        "depth": 1,
        "from": "Delegate",
        "to": "Sales",
        "kind": "employee",
        "status": "done",
        "request_preview": long_request[:200],
        "cost_usd": "0.100000",
        "send_back_of": None,
        "created_at": h1.created_at.isoformat(),
        "ended_at": h1.ended_at.isoformat(),
        "waited_on_approval": True,
    }
    assert second["parent_handoff_id"] == h1.id and second["depth"] == 2
    assert (second["from"], second["to"], second["kind"]) == ("Sales", "Drafter name", "agent")
    assert second["cost_usd"] == "0.020000" and second["waited_on_approval"] is False
    assert third["send_back_of"] == h1.id and third["parent_handoff_id"] is None
    assert third["status"] == "running" and third["ended_at"] is None
    assert third["cost_usd"] == "0.040000"  # still running: its job's spend so far


async def test_trace_from_child_job_resolves_root(app):
    _key(app)
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        await db.commit()
    root, sales_job, _rows, _long = await _world(app, owner)
    async with app.state.sessionmaker() as db:
        from_root = await trace.trace(db, owner.id, root.id, settings=app.state.settings)
        from_child = await trace.trace(db, owner.id, sales_job.id, settings=app.state.settings)
    assert from_child == from_root


async def test_trace_owner_only(app):
    _key(app)
    c, owner = await _signup(app, "own@example.com")
    other, _stranger = await _signup(app, "other@example.com")
    root, sales_job, _rows, _long = await _world(app, owner)
    try:
        r = await c.get(f"/api/handoffs/trace/{sales_job.id}")
        assert r.status_code == 200, r.text
        assert r.json()["root"]["job_id"] == root.id
        r = await other.get(f"/api/handoffs/trace/{root.id}")
        assert r.status_code == 404
        assert r.json()["detail"] == "That task wasn't found."
        assert (await c.get("/api/handoffs/trace/asj_nope")).status_code == 404
        r = await c.get(f"/api/handoffs/trace/{root.id}", headers={"x-api-key": "zlm_x"})
        assert r.status_code == 403
    finally:
        await c.aclose()
        await other.aclose()


# --- approval cards ---------------------------------------------------------------------------


async def _approval_by(app, owner, job: AssistantJob, agent_id: str) -> str:
    async with app.state.sessionmaker() as db:
        _plain, token = await issue_token(
            db, owner.id, "employee", "Employee job", agent_id=agent_id
        )
        await db.execute(
            update(AssistantJob).where(AssistantJob.id == job.id).values(token_id=token.id)
        )
        made = await svc.create(
            db,
            owner_id=owner.id,
            agent_id=agent_id,
            token_id=token.id,
            summary="Send mail",
            items=[ItemIn("gmail", SEND, "send", {"to": "a@b.co", "body": "hi"}, "Mail")],
            settings=app.state.settings,
        )
        await db.commit()
        return made.id


async def test_approval_in_chain_shows_names(app):
    _key(app)
    c, owner = await _signup(app, "own@example.com")
    async with app.state.sessionmaker() as db:
        sales = await _employee(db, owner, "Sales")
        writer = await _employee(db, owner, "Writer")
        await rename(db, sales, "Sales")
        await rename(db, writer, "Writer")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id)
        db.add(thread)
        await db.flush()
        root = await _job(db, owner.id, thread.id, delegate, "assistant")
        wthread = AssistantThread(owner_id=owner.id, agent_id=writer, handoff=True)
        db.add(wthread)
        await db.flush()
        row = await _handoff(
            db,
            app.state.settings,
            root,
            root,
            writer,
            "employee",
            2,
            [delegate, sales, writer],
            status="running",
        )
        writer_job = await _job(db, owner.id, wthread.id, writer, "employee", handoff_id=row.id)
        await db.commit()
    approval_id = await _approval_by(app, owner, writer_job, writer)
    try:
        async with app.state.sessionmaker() as db:
            assert (await db.get(Approval, approval_id)).handoff_id == row.id
        one = (await c.get(f"/api/approvals/{approval_id}")).json()
        assert one["chain"] == ["Delegate", "Sales", "Writer"]
        listed = (await c.get("/api/approvals")).json()["approvals"]
        assert next(a for a in listed if a["id"] == approval_id)["chain"] == [
            "Delegate",
            "Sales",
            "Writer",
        ]
    finally:
        await c.aclose()


async def test_approval_outside_chain_has_no_chain(app):
    _key(app)
    c, owner = await _signup(app, "own@example.com")
    async with app.state.sessionmaker() as db:
        writer = await _employee(db, owner, "Writer")
        thread = AssistantThread(owner_id=owner.id, agent_id=writer, routine_id=new_id("rtn"))
        db.add(thread)
        await db.flush()
        job = await _job(db, owner.id, thread.id, writer, "employee")
        await db.commit()
    approval_id = await _approval_by(app, owner, job, writer)
    try:
        async with app.state.sessionmaker() as db:
            assert (await db.get(Approval, approval_id)).handoff_id is None
        one = (await c.get(f"/api/approvals/{approval_id}")).json()
        assert one["chain"] is None
    finally:
        await c.aclose()


async def test_a_chain_card_is_never_merged_with_an_own_card(app):
    """The same action asked in a chain and outside it: two cards, each with its own chain."""
    _key(app)
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        writer = await _employee(db, owner, "Writer")
        delegate = (await ensure_identity(db, owner.id)).agent_id
        thread = AssistantThread(owner_id=owner.id, agent_id=writer, routine_id=new_id("rtn"))
        db.add(thread)
        await db.flush()
        own = await _job(db, owner.id, thread.id, writer, "employee")
        root = await _job(db, owner.id, thread.id, delegate, "assistant")
        row = await _handoff(
            db, app.state.settings, root, root, writer, "employee", 1, [delegate, writer]
        )
        chained = await _job(db, owner.id, thread.id, writer, "employee", handoff_id=row.id)
        await db.commit()
    first = await _approval_by(app, owner, own, writer)
    second = await _approval_by(app, owner, chained, writer)
    assert first != second
