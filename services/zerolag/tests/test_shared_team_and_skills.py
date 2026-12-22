"""Level 10 plan 2a, Task 5: teams through a shared lead, and skills through the agent.

Priya shares her lead AI employee with her organisation; its Can ask list names her Writer.
Rahul's run of the lead hands work to the Writer as Rahul (his job, his token, his cost). He
reaches the Writer only that way: never directly, never through his own Delegate or his own
employees' lists. The lead's pinned skills load from Priya's library in his run, without
appearing in his own.
"""

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, use
from test_employees import _plan

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.builder.models import PrdVersion, Project
from zerolag.config import Settings
from zerolag.employees import spec as employee_spec
from zerolag.employees import who
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.feedback.models import FeedbackItem
from zerolag.handoffs import feedback as handoff_feedback
from zerolag.handoffs import members
from zerolag.handoffs import tools as ask
from zerolag.handoffs.members import CanAskError
from zerolag.handoffs.models import CanAsk, Handoff
from zerolag.ids import new_id
from zerolag.knowledge import tool as knowledge_tool
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.proxy.tokens import ModelToken
from zerolag.skills import library
from zerolag.skills import tools as skill_tools
from zerolag.skills.format import ParsedSkill
from zerolag.skills.models import SkillPref

DBOS_DB = side_db("zerolag_dbos_test_shared_team")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
PW = "correct horse battery"
SKILL = "lead-follow-up"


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


@pytest_asyncio.fixture
async def running(app) -> AsyncIterator:
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


# --- people, employees and the team ----------------------------------------------------------


async def _person(app, email: str) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=email, password_hash="x")
        db.add(user)
        await db.flush()
        await orgs.create_personal_org(db, user)
        await db.commit()
        return user.id


async def _join(app, admin_id: str, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, user_id)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()


async def _employee(app, owner: str, name: str, skills: list[dict] | None = None) -> str:
    plan = _plan()
    plan["role"] = {**plan["role"], "name": name}
    data: dict = {"template": "employee", "job": f"{name} job", "employee": plan}
    if skills is not None:
        data["skills"] = skills
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner, title=name, prompt="", status="ready")
        db.add(project)
        await db.flush()
        db.add(PrdVersion(project_id=project.id, owner_id=owner, version=1, data=data))
        await db.flush()
        await activate(db, project, 1)
        await db.commit()
        return project.id


async def _share(app, owner: str, project_id: str) -> str:
    async with app.state.sessionmaker() as db:
        owner_user = await db.get(User, owner)
        org_id = (await orgs.membership(db, owner)).org_id
        row = await shares.share(db, owner_user, "agent", project_id, "organisation", org_id)
        await db.commit()
        return row.id


async def _withdraw(app, owner: str, share_id: str) -> None:
    async with app.state.sessionmaker() as db:
        await shares.withdraw(db, await db.get(User, owner), share_id)
        await db.commit()


async def _team(app, *, pin: bool = False):
    """Priya's lead (shared with her organisation) may ask her Writer; her Other employee is
    on no list. Rahul is a member of her organisation."""
    priya = await _person(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    refs = [{"name": SKILL, "version": 1}] if pin else None
    lead = await _employee(app, priya, "Lead", skills=refs)
    writer = await _employee(app, priya, "Writer")
    other = await _employee(app, priya, "Other")
    async with app.state.sessionmaker() as db:
        await members.set_can_ask(db, priya, lead, [writer])
        await db.commit()
    share_id = await _share(app, priya, lead)
    return priya, rahul, lead, writer, other, share_id


async def _job_ctx(app, person: str, project_id: str, **thread) -> jobs.JobContext:
    """A job row of `person` on the employee (no workflow), and its context."""
    async with app.state.sessionmaker() as db:
        # A routine-like thread: a person has one plain chat thread per employee.
        row = AssistantThread(
            owner_id=person, agent_id=project_id, routine_id=new_id("rtn"), title="Run", **thread
        )
        db.add(row)
        await db.flush()
        job = AssistantJob(
            thread_id=row.id,
            owner_id=person,
            agent_id=project_id,
            kind=employee_spec.KIND,
            model="m",
            max_steps=10,
            max_usd=1,
            max_seconds=600,
            input_json="x",
        )
        db.add(job)
        await db.commit()
    return jobs.JobContext(app, job.id, person, row.id, project_id, employee_spec.KIND)


async def _delegate_ctx(app, person: str) -> jobs.JobContext:
    async with app.state.sessionmaker() as db:
        delegate = (await ensure_identity(db, person)).agent_id
        thread = AssistantThread(owner_id=person)
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=person,
            agent_id=delegate,
            kind="assistant",
            model="m",
            max_steps=10,
            max_usd=1,
            max_seconds=600,
            input_json="x",
        )
        db.add(job)
        await db.commit()
    return jobs.JobContext(app, job.id, person, thread.id, delegate, "assistant")


async def _ended(app, job_id: str, timeout: float = 15.0) -> AssistantJob:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, job_id)
        if job.status in ("done", "error", "stopped"):
            return job
        assert loop.time() < end, f"job is {job.status} ({job.error})"
        await asyncio.sleep(0.05)


async def _handoff_thread(app, person: str, member: str) -> str:
    async with app.state.sessionmaker() as db:
        row = AssistantThread(owner_id=person, agent_id=member, handoff=True, title="Asked")
        db.add(row)
        await db.commit()
        return row.id


async def _forged_handoff(app, ctx: jobs.JobContext, member: str, thread_id: str) -> str:
    """A hand-off row of the person's, as if `ctx`'s job had asked `member`."""
    async with app.state.sessionmaker() as db:
        row = Handoff(
            owner_id=ctx.owner_id,
            root_job_id=ctx.job_id,
            caller_job_id=ctx.job_id,
            caller_seq=0,
            caller_agent_id=ctx.agent_id,
            callee_project_id=member,
            callee_kind="employee",
            depth=1,
            chain=[ctx.agent_id, member],
            thread_id=thread_id,
            status="queued",
            input_json=jobs.seal({"request": "hi"}, app.state.settings),
        )
        db.add(row)
        await db.commit()
        return row.id


async def _start_handoff(app, person: str, member: str, thread_id: str, handoff_id: str):
    return await jobs.start_job(
        app,
        owner_id=person,
        thread_id=thread_id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "hi"}],
        agent_id=member,
        handoff_id=handoff_id,
    )


async def _save_skill(app, owner: str, body: str) -> None:
    async with app.state.sessionmaker() as db:
        await library.save(
            db,
            owner,
            ParsedSkill(name=SKILL, description=f"{body} desc", body=body, files={}),
            source="yours",
        )
        await db.commit()


# --- tests -----------------------------------------------------------------------------------


async def test_shared_lead_hands_off_to_member_as_user(running):
    app = running
    priya, rahul, lead, writer, other, share_id = await _team(app)
    probe = await _job_ctx(app, rahul, lead)
    tools, section = await ask.ask_tools(probe)
    # Only the lead's list, resolved in Priya's projects: the Writer, never Other.
    assert [t.description for t in tools] == ["Ask Writer (AI employee): Writer job"]
    assert "- ask_writer: Writer — Writer job" in section and "Other job" not in section
    name = tools[0].name

    def turn(messages: list) -> list[dict]:
        first = json.dumps(messages[0]["content"])
        if "another of the owner's agents" in first:
            return [use("final_answer", {"text": "Drafted for Rahul."}, 5)]
        if len(messages) == 1:
            return [PLAN, use(name, {"request": "Draft the reply."}, 1)]
        return [use("final_answer", {"text": "Done."}, 9)]

    Script(app, turn, turn, turn)
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=rahul, agent_id=lead, title="Chat")
        db.add(thread)
        await db.commit()
    job_id = await jobs.start_job(
        app,
        owner_id=rahul,
        thread_id=thread.id,
        kind=employee_spec.KIND,
        messages=[{"role": "user", "content": "Reply to Acme."}],
        agent_id=lead,
    )
    job = await _ended(app, job_id)
    assert job.status == "done", job.error
    async with app.state.sessionmaker() as db:
        (row,) = (await db.scalars(select(Handoff).where(Handoff.root_job_id == job_id))).all()
        member_job = await db.get(AssistantJob, row.job_id)
        member_thread = await db.get(AssistantThread, row.thread_id)
        token = await db.get(ModelToken, member_job.token_id)
        assert await members.name_of(db, rahul, writer) == "Writer"
    assert (row.owner_id, row.callee_project_id, row.status) == (rahul, writer, "done")
    assert (member_job.owner_id, member_job.agent_id, member_job.status) == (rahul, writer, "done")
    assert member_thread.owner_id == rahul and member_thread.title.startswith("Asked by Lead:")
    assert (token.owner_id, token.agent_id) == (rahul, writer)
    # Rahul's approvals and memories may name the Writer while the lead is shared with him.
    async with app.state.sessionmaker() as db:
        user = await db.get(User, rahul)
        assert {p.id for p in await who.usable_projects(db, user, {writer, other})} == {writer}
    await _withdraw(app, priya, share_id)
    async with app.state.sessionmaker() as db:
        user = await db.get(User, rahul)
        assert await who.usable_projects(db, user, {writer}) == []
    assert await ask.ask_tools(await _job_ctx(app, rahul, lead)) == ([], "")


async def test_member_not_startable_directly_by_user(running):
    app = running
    priya, rahul, lead, writer, other, share_id = await _team(app)
    # A plain chat with the Writer: not his, not shared with him.
    async with app.state.sessionmaker() as db:
        chat = AssistantThread(owner_id=rahul, agent_id=writer, title="Chat")
        db.add(chat)
        await db.commit()
        with pytest.raises(LookupError):
            await who.employee_for(db, rahul, writer)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await jobs.start_job(
            app,
            owner_id=rahul,
            thread_id=chat.id,
            kind=employee_spec.KIND,
            messages=[{"role": "user", "content": "hi"}],
            agent_id=writer,
        )
    lead_ctx = await _job_ctx(app, rahul, lead)
    # A hand-off from the lead to someone not on its list (Other) is refused.
    other_thread = await _handoff_thread(app, rahul, other)
    bad = await _forged_handoff(app, lead_ctx, other, other_thread)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start_handoff(app, rahul, other, other_thread, bad)
    # A hand-off "from" his own Delegate to the Writer is refused.
    delegate_ctx = await _delegate_ctx(app, rahul)
    writer_thread = await _handoff_thread(app, rahul, writer)
    bad = await _forged_handoff(app, delegate_ctx, writer, writer_thread)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start_handoff(app, rahul, writer, writer_thread, bad)
    # A hand-off row naming the lead but made by someone else's job is refused.
    priya_ctx = await _job_ctx(app, priya, lead)
    async with app.state.sessionmaker() as db:
        row = Handoff(
            owner_id=rahul,
            root_job_id=priya_ctx.job_id,
            caller_job_id=priya_ctx.job_id,
            caller_seq=0,
            caller_agent_id=lead,
            callee_project_id=writer,
            callee_kind="employee",
            depth=1,
            chain=[lead, writer],
            thread_id=writer_thread,
            status="queued",
            input_json=jobs.seal({"request": "hi"}, app.state.settings),
        )
        db.add(row)
        await db.commit()
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start_handoff(app, rahul, writer, writer_thread, row.id)
    # The real path works: his own job on the shared lead asking the Writer.
    Script(app, [use("final_answer", {"text": "ok"})])
    good_thread = await _handoff_thread(app, rahul, writer)
    good = await _forged_handoff(app, lead_ctx, writer, good_thread)
    job = await _ended(app, await _start_handoff(app, rahul, writer, good_thread, good))
    assert (job.owner_id, job.agent_id, job.status) == (rahul, writer, "done")
    # Once the lead's share is withdrawn, the same hand-off starts nothing.
    await _withdraw(app, priya, share_id)
    later_thread = await _handoff_thread(app, rahul, writer)
    later = await _forged_handoff(app, lead_ctx, writer, later_thread)
    with pytest.raises(jobs.JobRefused, match="That AI employee isn't available."):
        await _start_handoff(app, rahul, writer, later_thread, later)


async def test_users_delegate_cannot_ask_owners_members(app):
    priya, rahul, lead, writer, other, _ = await _team(app)
    delegate = await _delegate_ctx(app, rahul)
    assert await ask.ask_tools(delegate) == ([], "")
    async with app.state.sessionmaker() as db:
        assert await members.members_for(db, rahul, None) == []
        # Nor through a list of his own: setting it refuses, and a forged row lists nothing.
        mine = await _employee(app, rahul, "Mine")
        with pytest.raises(CanAskError):
            await members.set_can_ask(db, rahul, mine, [writer])
        await db.rollback()
        db.add(
            CanAsk(employee_project_id=mine, member_project_id=writer, owner_id=rahul, position=0)
        )
        await db.commit()
        assert await members.members_for(db, rahul, mine) == []
        # Nor by listing the lead's members: the Can ask routes stay the owner's.
        with pytest.raises(CanAskError):
            await members.owned_employee_project(db, rahul, lead)
    assert await ask.ask_tools(await _job_ctx(app, rahul, mine)) == ([], "")
    # A member's own run as Rahul asks nobody further (only the shared lead reaches members).
    async with app.state.sessionmaker() as db:
        await members.set_can_ask(db, priya, writer, [other])
        await db.commit()
    assert await ask.ask_tools(await _job_ctx(app, rahul, writer)) == ([], "")


async def test_pinned_owner_skill_loads_in_users_run(app):
    priya = await _person(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    await _save_skill(app, priya, "Priya's steps")
    await _save_skill(app, rahul, "Rahul's steps")  # the same name in his own library
    lead = await _employee(app, priya, "Lead", skills=[{"name": SKILL, "version": 1}])
    await _share(app, priya, lead)
    ctx = await _job_ctx(app, rahul, lead)
    spec = await employee_spec.build(ctx)
    assert f"- {SKILL}: Priya's steps desc" in spec.system_prompt
    assert "Rahul's steps" not in spec.system_prompt
    use_skill = next(t for t in spec.tools if t.name == skill_tools.USE_SKILL)
    out = await use_skill.run(ctx, {"name": SKILL})
    assert "Priya's steps" in out.result["text"] and "Rahul's" not in out.result["text"]
    # A skill of Priya's the lead doesn't pin isn't reachable.
    async with app.state.sessionmaker() as db:
        await library.save(
            db,
            priya,
            ParsedSkill(name="other-skill", description="d", body="secret", files={}),
            source="yours",
        )
        await db.commit()
    out = await use_skill.run(ctx, {"name": "other-skill"})
    assert out.result["text"] == "This skill isn't one of yours."
    # His use touches neither his own same-named skill nor Priya's preferences.
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(SkillPref)) == 0
    # Priya's own run is unchanged.
    own = await employee_spec.build(await _job_ctx(app, priya, lead))
    assert f"- {SKILL}: Priya's steps desc" in own.system_prompt


async def test_owner_skill_not_in_users_library(app):
    priya = await _person(app, "priya@x.io")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/auth/signup", json={"email": "rahul@x.io", "password": PW})
        assert r.status_code == 201
        async with app.state.sessionmaker() as db:
            rahul = await db.scalar(select(User.id).where(User.email == "rahul@x.io"))
        await _join(app, priya, rahul)
        await _save_skill(app, priya, "Priya's steps")
        lead = await _employee(app, priya, "Lead", skills=[{"name": SKILL, "version": 1}])
        await _share(app, priya, lead)
        r = await c.get("/api/skills")
        assert r.status_code == 200
        assert SKILL not in {s["name"] for s in r.json()}
        r = await c.get(f"/api/skills/{SKILL}")
        assert r.status_code == 404
    async with app.state.sessionmaker() as db:
        assert await library.get(db, rahul, SKILL) is None


async def test_knowledge_search_reads_only_reached_agents(app, kdb, monkeypatch):
    priya, rahul, lead, writer, other, _ = await _team(app)
    stranger = await _person(app, "stranger@x.io")
    seen = []

    async def fake_retrieve(db, app_, scope, query, *, k=None):
        seen.append(scope.document_ids)
        return [], None

    monkeypatch.setattr(knowledge_tool, "retrieve_passages", fake_retrieve)
    async with app.state.sessionmaker() as db:
        await knowledge_tool.search(db, app, rahul, lead, "q", 3)
        await knowledge_tool.search(db, app, rahul, writer, "q", 3)  # a member of the shared lead
        await knowledge_tool.search(db, app, rahul, other, "q", 3)  # not in his reach
        await knowledge_tool.search(db, app, stranger, lead, "q", 3)
        await knowledge_tool.search(db, app, priya, lead, "q", 3)
        assert await knowledge_tool.project_id_for(db, rahul, writer) == writer
        assert await knowledge_tool.project_id_for(db, rahul, other) is None
    # Each search reads only the reached agent's scope (none of these agents has documents);
    # graph mode takes its account from the scope's documents (test_wiki_scope).
    assert seen == [frozenset()] * 5


async def test_send_back_of_users_handoff_makes_no_owner_feedback(app):
    _priya, rahul, lead, writer, _other, _ = await _team(app)
    ctx = await _job_ctx(app, rahul, lead)
    thread_id = await _handoff_thread(app, rahul, writer)
    handoff_id = await _forged_handoff(app, ctx, writer, thread_id)
    member = await _job_ctx(app, rahul, writer)
    async with app.state.sessionmaker() as db:
        row = await db.get(Handoff, handoff_id)
        row.status, row.job_id = "done", member.job_id
        row.result_json = jobs.seal({"text": "Rahul's draft"}, app.state.settings)
        await db.commit()
        got = await handoff_feedback.record_send_back(app, db, row, "Fix the tone")
    assert got is None
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(FeedbackItem)) == 0
        assert await db.scalar(select(Employee.id).where(Employee.project_id == writer))


async def test_pausing_member_stops_users_handoffs(app):
    from zerolag.handoffs import lifecycle

    priya, rahul, lead, writer, _other, _ = await _team(app)
    ctx = await _job_ctx(app, rahul, lead)
    queued = await _forged_handoff(app, ctx, writer, await _handoff_thread(app, rahul, writer))
    serving = await _job_ctx(app, rahul, writer)
    running_id = await _forged_handoff(app, ctx, writer, await _handoff_thread(app, rahul, writer))
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, serving.job_id)
        job.handoff_id = running_id
        row = await db.get(Handoff, running_id)
        row.status, row.job_id = "running", serving.job_id
        await db.commit()
    async with app.state.sessionmaker() as db:
        await lifecycle.stop_member(db, priya, writer, app.state.settings)
        await db.commit()
    async with app.state.sessionmaker() as db:
        assert (await db.get(Handoff, queued)).status == "stopped"
        assert (await db.get(AssistantJob, serving.job_id)).stop_requested is True


async def test_owners_deployed_agent_not_called_in_users_run(app):
    from test_handoffs_members import _agent

    from zerolag.handoffs import chain, to_agent

    priya, rahul, lead, writer, _other, _ = await _team(app)
    async with app.state.sessionmaker() as db:
        drafter = await _agent(db, await db.get(User, priya), "chat", "running", "Drafter")
        await members.set_can_ask(db, priya, lead, [writer, drafter])
        await db.commit()
        listed = await members.members_for(db, priya, lead)
    assert [m.project_id for m in listed] == [writer, drafter]  # Priya's own run asks both
    ctx = await _job_ctx(app, rahul, lead)
    tools, _ = await ask.ask_tools(ctx)
    # A deployed agent runs on Priya's account and cost: Rahul's run of the lead never calls it.
    assert [t.description for t in tools] == ["Ask Writer (AI employee): Writer job"]
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, ctx.job_id)
        pos = await chain.position_of(db, job)
    out = await to_agent.call(ctx, pos, listed[1], "hi", send_back_of=None, what_to_fix=None)
    assert out.result == {"ok": False, "error": chain.NOT_READY.format(name="Drafter name")}
    async with app.state.sessionmaker() as db:
        assert await db.scalar(select(func.count()).select_from(Handoff)) == 0
