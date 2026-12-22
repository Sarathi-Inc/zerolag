"""Level 10 plan 5, Task 4: an organisation admin hands a leaver's shared agents, AI employees
and skills to a current colleague.

Priya is the admin. Rahul shared things with the organisation and is leaving (or has left);
Anita receives them; Chen is a colleague who uses what Rahul shared.
"""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text
from test_employees import _plan
from test_runtime_deploy import (  # noqa: F401 - fixtures used by name
    _close_native,
    _no_deploy_outlives_its_test,
    agents,
    bearer,
    deployed,
    native_name,
    opened,
    public_client,
    settle_all,
)

from zerolag.accounts.models import User
from zerolag.agents.models import NativeRun
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.autonomy.models import AgentAutonomy, DeployEvent, Notice, ReleaseWatch
from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.config import Settings
from zerolag.connections.models import Approval, Connection
from zerolag.db import Base, import_all_models
from zerolag.employees import spec as employee_spec
from zerolag.employees import who
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeRoutinePerson
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.handoffs import members
from zerolag.handoffs.models import CanAsk
from zerolag.ids import new_id
from zerolag.improve.models import Improvement
from zerolag.knowledge.models import KnowledgeServiceBase
from zerolag.memory.models import Memory
from zerolag.orgs import access, handover, shares
from zerolag.orgs import service as orgs
from zerolag.orgs.models import Share
from zerolag.orgs.service import OrgError
from zerolag.outside.models import EmployeeKey, PersonalToken
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, hash_token
from zerolag.runtime.models import AgentRuntime
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill
from zerolag.skills.models import Skill
from zerolag.teams.models import TeamBuild
from zerolag.versions.models import AgentChange, AgentVersion, CaseRun, SavedCase
from zerolag_knowledge import models as kmodels
from zerolag_knowledge.models import KnowledgeBase

PW = "correct horse battery"
pytestmark = pytest.mark.usefixtures("kdb")


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "knowledge_dir": tmp_path / "k",
        }
    )


# --- people and things ------------------------------------------------------------------------


async def _signup(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201, r.text
    return c, (await c.get("/api/auth/me")).json()["id"]


async def _person(app, email: str) -> str:
    c, uid = await _signup(app, email)
    await c.aclose()
    return uid


async def _join(app, admin_id: str, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, admin_id), await db.get(User, user_id)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()


async def _leave(app, user_id: str) -> None:
    async with app.state.sessionmaker() as db:
        await orgs.leave(db, await db.get(User, user_id))
        await db.commit()


async def _org(app) -> dict[str, str]:
    """Priya (admin), Rahul, Anita and Chen in Priya's organisation."""
    ids = {n: await _person(app, f"{n}@x.io") for n in ("priya", "rahul", "anita", "chen")}
    for n in ("rahul", "anita", "chen"):
        await _join(app, ids["priya"], ids[n])
    return ids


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


async def _agent(app, owner: str, title: str) -> str:
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner, title=title, prompt="", status="ready")
        db.add(project)
        await db.commit()
        return project.id


async def _share(app, owner: str, kind: str, thing_id: str) -> str:
    async with app.state.sessionmaker() as db:
        user = await db.get(User, owner)
        org_id = (await orgs.membership(db, owner)).org_id
        row = await shares.share(db, user, kind, thing_id, "organisation", org_id)
        await db.commit()
        return row.id


async def _skill(app, owner: str, name: str, body: str = "Do it well.") -> str:
    async with app.state.sessionmaker() as db:
        doc = await library.save(
            db,
            owner,
            ParsedSkill(name=name, description=f"{name} desc", body=body, files={}),
            source="yours",
        )
        await db.commit()
        return doc.skill_id


async def _candidates(app, admin: str, giver: str) -> dict:
    async with app.state.sessionmaker() as db:
        out = await handover.handover_candidates(db, await db.get(User, admin), giver)
        await db.commit()
        return out


async def _hand_over(
    app, admin: str, giver: str, receiver: str, projects=(), skills=()
) -> handover.Result:
    async with app.state.sessionmaker() as db:
        out = await handover.hand_over(
            db, await db.get(User, admin), giver, receiver, list(projects), list(skills)
        )
        await db.commit()
        return out


async def _owner_of(app, model, pid: str) -> list[str]:
    async with app.state.sessionmaker() as db:
        col = getattr(model, "project_id", None) or model.lead_project_id
        return list(await db.scalars(select(model.owner_id).where(col == pid)))


# --- tests -----------------------------------------------------------------------------------


async def test_candidates_only_things_shared_with_this_org(app):
    ids = await _org(app)
    shared = await _employee(app, ids["rahul"], "Shared helper")
    await _employee(app, ids["rahul"], "Private helper")
    shared_skill = await _skill(app, ids["rahul"], "shared-notes")
    await _skill(app, ids["rahul"], "private-notes")
    await _share(app, ids["rahul"], "agent", shared)
    await _share(app, ids["rahul"], "skill", shared_skill)

    out = await _candidates(app, ids["priya"], ids["rahul"])
    assert [(a["id"], a["title"], a["kind"]) for a in out["agents"]] == [
        (shared, "Shared helper", "employee")
    ]
    assert out["skills"] == [{"id": shared_skill, "name": "shared-notes"}]

    # Someone in another organisation, with things shared there: nothing here.
    stranger = await _person(app, "stranger@y.io")
    theirs = await _employee(app, stranger, "Theirs")
    await _share(app, stranger, "agent", theirs)
    with pytest.raises(OrgError) as e:
        await _candidates(app, ids["priya"], stranger)
    assert (e.value.status, e.value.detail) == (404, handover.NOTHING_SHARED)
    # Anita shares nothing.
    with pytest.raises(OrgError) as e:
        await _candidates(app, ids["priya"], ids["anita"])
    assert e.value.detail == handover.NOTHING_SHARED


async def test_only_an_admin_hands_over_to_a_current_member(app):
    priya, pid_ = await _signup(app, "priya@x.io")
    chen, chen_id = await _signup(app, "chen@x.io")
    rahul_id = await _person(app, "rahul@x.io")
    anita_id = await _person(app, "anita@x.io")
    outsider = await _person(app, "outsider@y.io")
    for uid in (rahul_id, anita_id, chen_id):
        await _join(app, pid_, uid)
    helper = await _employee(app, rahul_id, "Helper")
    await _share(app, rahul_id, "agent", helper)
    try:
        url = f"/api/organisation/members/{rahul_id}/handover"
        body = {"to_user_id": anita_id, "project_ids": [helper], "skill_ids": []}
        r = await chen.get(url)
        assert (r.status_code, r.json()["detail"]) == (403, orgs.ADMIN_ONLY)
        r = await chen.post(url, json=body)
        assert (r.status_code, r.json()["detail"]) == (403, orgs.ADMIN_ONLY)

        r = await priya.post(url, json={**body, "to_user_id": outsider})
        assert r.status_code == 400
        assert r.json()["detail"] == "outsider@y.io isn't a member of your organisation."
        r = await priya.post(url, json={**body, "to_user_id": rahul_id})
        assert (r.status_code, r.json()["detail"]) == (400, handover.NOT_THEMSELVES)
        r = await priya.post(url, json={**body, "project_ids": []})
        assert (r.status_code, r.json()["detail"]) == (400, handover.NOTHING_CHOSEN)
        r = await priya.post(url, json={**body, "project_ids": ["prj_nope"]})
        assert r.status_code == 404
        async with app.state.sessionmaker() as db:
            assert (await db.get(Project, helper)).owner_id == rahul_id

        listed = await priya.get(url)
        assert listed.status_code == 200
        assert [a["id"] for a in listed.json()["agents"]] == [helper]
        r = await priya.post(url, json=body)
        assert r.status_code == 200, r.text
        assert r.json() == {
            "message": "Handed over to anita@x.io.",
            "project_ids": [helper],
            "skill_ids": [],
        }
        async with app.state.sessionmaker() as db:
            assert (await db.get(Project, helper)).owner_id == anita_id
    finally:
        await priya.aclose()
        await chen.aclose()


async def test_handover_moves_agent_and_its_parts(app):
    ids = await _org(app)
    rahul, anita = ids["rahul"], ids["anita"]
    pid = await _employee(app, rahul, "Helper")
    await _share(app, rahul, "agent", pid)
    async with app.state.sessionmaker() as db:
        build = Build(project_id=pid, owner_id=rahul, prd_version=1, status="ready")
        db.add(build)
        await db.flush()
        version = await db.scalar(select(AgentVersion).where(AgentVersion.project_id == pid))
        assert version is not None
        if await db.get(AgentAutonomy, pid) is None:
            db.add(AgentAutonomy(project_id=pid, owner_id=rahul))
        db.add_all(
            [
                BuilderTurn(project_id=pid, owner_id=rahul, input_json="{}", status="done"),
                AgentChange(project_id=pid, owner_id=rahul, kind="version", summary="v1"),
                SavedCase(
                    project_id=pid, owner_id=rahul, source="owner", case_ciphertext="x",
                    case_hash="h" * 64,
                ),
                CaseRun(project_id=pid, owner_id=rahul, version_number=1, status="done"),
                AgentRuntime(project_id=pid, owner_id=rahul),
                TeamBuild(lead_project_id=pid, owner_id=rahul, prd_version=1, status="ready"),
                DeployEvent(project_id=pid, owner_id=rahul, version_number=1),
                ReleaseWatch(
                    project_id=pid, owner_id=rahul, version_number=1, kind="rules", stage="closed"
                ),
                Notice(owner_id=rahul, project_id=pid, kind="released", title="t", body="b"),
                Improvement(project_id=pid, owner_id=rahul, base_version_id=version.id, status="review"),
                FeedbackItem(
                    project_id=pid, owner_id=rahul, source="owner", run_id="r", rating="up",
                    content_ciphertext="x",
                ),
                KnowledgeBase(
                    id=f"kb_{uuid4().hex}", account_id=rahul, name="own", level="agent",
                    agent_id=pid,
                ),
            ]
        )  # fmt: skip
        await db.commit()

    await _hand_over(app, ids["priya"], rahul, anita, [pid])

    for model in (
        Project,
        PrdVersion,
        BuilderTurn,
        Build,
        AgentVersion,
        AgentChange,
        SavedCase,
        CaseRun,
        AgentRuntime,
        Employee,
        TeamBuild,
        AgentAutonomy,
        DeployEvent,
        ReleaseWatch,
        Notice,
        Improvement,
        FeedbackItem,
    ):
        if model is Project:
            async with app.state.sessionmaker() as db:
                owners = [(await db.get(Project, pid)).owner_id]
        else:
            owners = await _owner_of(app, model, pid)
        assert owners and set(owners) == {anita}, model.__tablename__
    async with app.state.sessionmaker() as db:
        kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.agent_id == pid))
        assert kb.account_id == anita
        share = await db.scalar(select(Share).where(Share.thing_id == pid))
        assert (share.owner_id, share.created_by) == (anita, anita)


async def test_handover_keeps_shares_and_leaves_private_data(app):
    ids = await _org(app)
    rahul, anita, chen = ids["rahul"], ids["anita"], ids["chen"]
    pid = await _employee(app, rahul, "Helper")
    await _share(app, rahul, "agent", pid)
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(select(Employee).where(Employee.project_id == pid))
        old_thread = employee.chat_thread_id
        memory = Memory(
            owner_id=rahul,
            text="Rahul's secret",
            kind="fact",
            basis="stated",
            source_kind="chat",
            status="active",
            text_hash="m" * 64,
        )
        connection = Connection(owner_id=rahul, provider="composio", app="gmail")
        approval = Approval(
            owner_id=rahul,
            agent_id=pid,
            dedupe_key="d",
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
        db.add_all([memory, connection, approval])  # fmt: skip
        await db.commit()
        private = [(Memory, memory.id), (Connection, connection.id), (Approval, approval.id)]
    async with app.state.sessionmaker() as db:
        assert await who.reaches(db, chen, await db.get(Project, pid))

    await _hand_over(app, ids["priya"], rahul, anita, [pid])
    await _leave(app, rahul)

    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        assert project.owner_id == anita
        # Chen still uses it through the organisation share; Anita owns it.
        assert await who.shared_level(db, chen, project) == "use"
        assert await who.reaches(db, anita, project)
        employee = await db.scalar(select(Employee).where(Employee.project_id == pid))
        # Anita's chat thread is a fresh one of hers; Rahul's stays his.
        assert employee.chat_thread_id != old_thread
        mine = await db.get(AssistantThread, employee.chat_thread_id)
        assert mine.owner_id == anita and mine.title == "Helper"
        theirs = await db.get(AssistantThread, old_thread)
        assert theirs.owner_id == rahul
        anita_threads = (
            await db.scalars(select(AssistantThread.id).where(AssistantThread.owner_id == anita))
        ).all()
        assert old_thread not in anita_threads
        # Rahul's memory, app connection and approval stay his: never Anita's.
        for model, row_id in private:
            assert (await db.get(model, row_id)).owner_id == rahul, model.__tablename__


async def test_handover_lead_brings_team(app):
    ids = await _org(app)
    rahul, anita = ids["rahul"], ids["anita"]
    lead = await _employee(app, rahul, "Lead")
    writer = await _employee(app, rahul, "Writer")
    other_lead = await _employee(app, rahul, "Other lead")
    async with app.state.sessionmaker() as db:
        await members.set_can_ask(db, rahul, lead, [writer])
        await members.set_can_ask(db, rahul, other_lead, [writer])
        await db.commit()
    await _share(app, rahul, "agent", lead)
    out = await _candidates(app, ids["priya"], rahul)
    assert out["agents"] == [
        {"id": lead, "title": "Lead", "kind": "employee", "team_members": ["Writer"]}
    ]

    done = await _hand_over(app, ids["priya"], rahul, anita, [lead])
    assert done.project_ids == [lead, writer]
    async with app.state.sessionmaker() as db:
        assert (await db.get(Project, lead)).owner_id == anita
        assert (await db.get(Project, writer)).owner_id == anita
        assert (await db.get(Project, other_lead)).owner_id == rahul
        links = (await db.execute(select(CanAsk.employee_project_id, CanAsk.owner_id))).all()
        # The moved lead keeps its member; the lead that stayed loses the member that moved.
        assert links == [(lead, anita)]
        assert [m.project_id for m in await members.members_for(db, anita, lead)] == [writer]


async def test_handover_deployed_agent_bills_new_owner(app, upstream_mock, fake_target, agents):  # noqa: F811
    c, owner, pid, out = await deployed(app, upstream_mock)
    _, receiver = await _signup(app, f"{uuid4().hex}@x.com")
    await _join(app, owner, receiver)
    await _share(app, owner, "agent", pid)
    async with public_client(app) as pub:  # one of the agent's own end users
        alice = {**bearer(out["apiKey"]), "X-User-Id": "alice"}
        ran = await pub.post("/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=alice)
    assert ran.status_code == 200, ran.text
    async with app.state.sessionmaker() as db:
        before = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
    r = await c.post(
        f"/api/organisation/members/{owner}/handover",
        json={"to_user_id": receiver, "project_ids": [pid], "skill_ids": []},
    )
    assert r.status_code == 200, r.text
    await settle_all(app)  # the redeploy on the build it runs
    async with app.state.sessionmaker() as db:
        runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        assert runtime.owner_id == receiver and runtime.deployed_status == "running"
        token = await db.get(ModelToken, runtime.agent_token_id)
        assert token.owner_id == receiver and token.revoked_at is None
    # Runs inside Zerolag: the sealed model token is the same token (only its owner changed),
    # and the key and address stay.
    assert runtime.deployed_container == native_name(pid) and fake_target.containers == {}
    assert runtime.agent_token_id == before.agent_token_id
    assert opened(app, runtime.agent_token_sealed) == opened(app, before.agent_token_sealed)
    assert hash_token(opened(app, runtime.agent_token_sealed)) == token.token_hash
    assert opened(app, runtime.agent_key_sealed) == out["apiKey"]
    async with app.state.sessionmaker() as db:  # its history follows it, end users untouched
        runs = (await db.execute(select(NativeRun.project_id, NativeRun.user_id))).all()
    assert runs == [(pid, "alice")]

    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer(out["apiKey"])
        )
    assert ok.status_code == 200, ok.text
    async with app.state.sessionmaker() as db:
        spenders = set(
            await db.scalars(
                select(UsageEvent.owner_id).where(UsageEvent.created_at > runtime.deployed_at)
            )
        )
    assert spenders == {receiver}
    await c.aclose()


async def test_skill_clash_renamed(app):
    ids = await _org(app)
    rahul, anita = ids["rahul"], ids["anita"]
    theirs = await _skill(app, rahul, "notes", "Rahul's way")
    mine = await _skill(app, anita, "notes", "Anita's way")
    await _share(app, rahul, "skill", theirs)
    await _hand_over(app, ids["priya"], rahul, anita, skills=[theirs])
    async with app.state.sessionmaker() as db:
        moved, kept = await db.get(Skill, theirs), await db.get(Skill, mine)
        assert (moved.owner_id, moved.name) == (anita, "notes-from-rahul")
        assert (moved.previous_owner_id, moved.previous_name) == (rahul, "notes")
        assert (kept.owner_id, kept.name) == (anita, "notes")
        share = await db.scalar(select(Share).where(Share.thing_id == theirs))
        assert share.owner_id == anita
    assert handover._renamed("notes", "rahul@x.io", {"notes-from-rahul"}) == "notes-from-rahul-2"
    long = "a" * 60
    assert len(handover._renamed(long, "rahul@x.io", set())) <= 64


async def test_pins_follow_handed_over_skill(app):
    ids = await _org(app)
    rahul, anita, chen = ids["rahul"], ids["anita"], ids["chen"]
    skill_id = await _skill(app, rahul, "notes", "Rahul's way")
    await _skill(app, anita, "notes", "Anita's way")  # the moved one is renamed
    await _share(app, rahul, "skill", skill_id)
    # Rahul's own agent pins his skill; Chen's agent pins it by Rahul.
    rahuls = await _employee(app, rahul, "Rahul's", skills=[{"name": "notes", "version": 1}])
    await _share(app, rahul, "agent", rahuls)
    async with app.state.sessionmaker() as db:
        before = await library.resolve(db, chen, "notes", 1, rahul)
        assert before is not None and before.skill_id == skill_id

    await _hand_over(app, ids["priya"], rahul, anita, [rahuls], [skill_id])

    async with app.state.sessionmaker() as db:
        # Chen's pin by Rahul still finds the same skill, now Anita's and shared with Chen.
        after = await library.resolve(db, chen, "notes", 1, rahul)
        assert after is not None and after.skill_id == skill_id and after.body == "Rahul's way"
        # Anita herself, with a pin by Rahul, reads it as her own.
        assert (await library.resolve(db, anita, "notes", 1, rahul)).skill_id == skill_id
        # The moved agent's plan names the skill by its new name.
        data = await db.scalar(select(PrdVersion.data).where(PrdVersion.project_id == rahuls))
        assert data["skills"] == [{"name": "notes-from-rahul", "version": 1}]
        doc = await library.resolve(db, anita, "notes-from-rahul", 1)
        assert doc is not None and doc.skill_id == skill_id


async def test_former_member_things_can_be_handed_over(app):
    ids = await _org(app)
    rahul, anita, chen = ids["rahul"], ids["anita"], ids["chen"]
    pid = await _employee(app, rahul, "Helper")
    await _share(app, rahul, "agent", pid)
    await _leave(app, rahul)
    async with app.state.sessionmaker() as db:
        assert not await who.reaches(db, chen, await db.get(Project, pid))
        listed = await handover.former_members(db, await db.get(User, ids["priya"]))
        await db.commit()
    assert listed == [{"user_id": rahul, "email": "rahul@x.io", "things": 1}]
    out = await _candidates(app, ids["priya"], rahul)
    assert [a["id"] for a in out["agents"]] == [pid]

    await _hand_over(app, ids["priya"], rahul, anita, [pid])
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        assert project.owner_id == anita
        assert await who.reaches(db, chen, project)  # the organisation share works again
        assert await handover.former_members(db, await db.get(User, ids["priya"])) == []


async def test_giver_jobs_stopped_and_keys_revoked(app):
    ids = await _org(app)
    rahul, anita = ids["rahul"], ids["anita"]
    pid = await _employee(app, rahul, "Helper")
    other = await _employee(app, rahul, "Kept")
    await _share(app, rahul, "agent", pid)
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(select(Employee).where(Employee.project_id == pid))
        thread = AssistantThread(
            owner_id=rahul, agent_id=pid, title="Run", routine_id=new_id("rtn")
        )
        db.add(thread)
        await db.flush()
        job = AssistantJob(
            thread_id=thread.id,
            owner_id=rahul,
            agent_id=pid,
            kind=employee_spec.KIND,
            model="m",
            max_steps=10,
            max_usd=1,
            max_seconds=600,
            input_json="x",
            status="running",
        )
        db.add(job)
        key = EmployeeKey(employee_id=employee.id, owner_id=rahul, name="k", key_hash=uuid4().hex)
        db.add(key)
        token = PersonalToken(
            owner_id=rahul,
            name="t",
            token_hash=uuid4().hex,
            permissions=["read"],
            project_ids=[pid, other],
            daily_cap_usd=1,
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
        db.add(token)
        routines = (
            await db.scalars(
                select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
            )
        ).all()
        for routine in routines:
            db.add(EmployeeRoutinePerson(routine_id=routine.id, owner_id=rahul, enabled=True))
        await db.commit()
        job_id, key_id, token_id = job.id, key.id, token.id
    await _leave(app, rahul)

    await _hand_over(app, ids["priya"], rahul, anita, [pid])

    async with app.state.sessionmaker() as db:
        assert (await db.get(AssistantJob, job_id)).stop_requested is True
        assert (await db.get(EmployeeKey, key_id)).revoked_at is not None
        assert (await db.get(PersonalToken, token_id)).project_ids == [other]
        assert (await db.scalar(select(func.count()).select_from(EmployeeRoutinePerson)) or 0) == 0
        assert all(
            not r.enabled
            for r in await db.scalars(
                select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
            )
        )


def test_every_owned_agent_table_moves_or_stays():
    """A table with an owner and an agent column is either moved by a handover or stays
    with the giver for a stated reason: a new table can't be missed silently."""
    import_all_models()
    owner_cols = {"owner_id", "account_id", "user_id", "person_id", "created_by"}

    def names_an_agent(col: str) -> bool:
        return col.endswith(("agent_id", "project_id", "project_ids")) or col in {
            "employee_id",
            "routine_id",
            "skill_id",
        }

    found = set()
    for metadata in (Base.metadata, KnowledgeServiceBase.metadata, kmodels.Base.metadata):
        for table in metadata.sorted_tables:
            cols = set(table.c.keys())
            if cols & owner_cols and any(names_an_agent(c) for c in cols):
                found.add(table.fullname)
    assert "knowledge.knowledge_bases" in found  # the knowledge package's tables are read
    for name in (
        "memories",
        "personal_tokens",
        "preview_sessions",
        "project_collaborators",
        "project_invite_links",
        "skill_prefs",
    ):
        assert name in found, name
    for name in ("native_runs", "native_conversations", "native_memories", "native_feedback"):
        assert name in found and name in handover.FOLLOWS, name
    unlisted = found - set(handover.MOVES) - set(handover.STAYS) - set(handover.FOLLOWS)
    assert not unlisted, f"say whether a handover moves these: {sorted(unlisted)}"
    moves, stays, follows = set(handover.MOVES), set(handover.STAYS), set(handover.FOLLOWS)
    assert not (moves & stays or moves & follows or stays & follows)
    assert all(r.strip() for r in (*handover.STAYS.values(), *handover.FOLLOWS.values()))


async def test_handover_is_one_transaction(app):
    """A refusal part-way leaves nothing moved."""
    ids = await _org(app)
    pid = await _employee(app, ids["rahul"], "Helper")
    await _share(app, ids["rahul"], "agent", pid)
    async with app.state.sessionmaker() as db:
        with pytest.raises(OrgError):
            await handover.hand_over(
                db,
                await db.get(User, ids["priya"]),
                ids["rahul"],
                ids["anita"],
                [pid],
                [],
                deploying=frozenset({pid}),
            )
        await db.rollback()
        assert (await db.get(Project, pid)).owner_id == ids["rahul"]
        assert (await db.execute(text("SELECT 1"))).scalar() == 1


async def test_former_members_thing_shared_in_their_new_org_is_not_taken(app):
    """Rahul shared X with A, left, joined B and shared X there too: A's admin can't take it
    (nor delete B's shares). A thing shared only with A still can be."""
    ids = await _org(app)
    rahul = ids["rahul"]
    x = await _employee(app, rahul, "X")
    only_a = await _employee(app, rahul, "Only A")
    await _share(app, rahul, "agent", x)
    await _share(app, rahul, "agent", only_a)
    await _leave(app, rahul)
    bob = await _person(app, "bob@z.io")
    await _join(app, bob, rahul)
    b_share = await _share(app, rahul, "agent", x)

    out = await _candidates(app, ids["priya"], rahul)
    assert [a["id"] for a in out["agents"]] == [only_a]
    async with app.state.sessionmaker() as db:
        listed = await handover.former_members(db, await db.get(User, ids["priya"]))
        await db.commit()
    assert listed == [{"user_id": rahul, "email": "rahul@x.io", "things": 1}]
    with pytest.raises(OrgError) as e:
        await _hand_over(app, ids["priya"], rahul, ids["anita"], [x])
    assert e.value.status == 404
    async with app.state.sessionmaker() as db:
        assert (await db.get(Project, x)).owner_id == rahul
        assert await db.get(Share, b_share) is not None


@pytest.mark.parametrize("work", ["build", "builder_turn", "improver"])
async def test_handover_refused_while_work_is_in_flight(app, monkeypatch, work):
    ids = await _org(app)
    pid = await _employee(app, ids["rahul"], "Helper")
    await _share(app, ids["rahul"], "agent", pid)
    if work == "build":
        from zerolag.generate import build as build_module

        monkeypatch.setattr(build_module, "_running", {pid})
    async with app.state.sessionmaker() as db:
        if work == "builder_turn":
            db.add(
                BuilderTurn(
                    project_id=pid, owner_id=ids["rahul"], input_json="{}", status="running"
                )
            )
        if work == "improver":
            version = await db.scalar(select(AgentVersion).where(AgentVersion.project_id == pid))
            db.add(
                Improvement(
                    project_id=pid, owner_id=ids["rahul"], base_version_id=version.id,
                    status="running",
                )
            )  # fmt: skip
        await db.commit()
    with pytest.raises(OrgError) as e:
        await _hand_over(app, ids["priya"], ids["rahul"], ids["anita"], [pid])
    assert (e.value.status, e.value.detail) == (
        409,
        "Helper is being built or changed right now. Try again in a minute.",
    )
    async with app.state.sessionmaker() as db:
        assert (await db.get(Project, pid)).owner_id == ids["rahul"]


async def test_a_share_made_during_the_handover_follows_the_receiver(app, monkeypatch):
    """A share the giver made while the handover ran (`share()` reads the project unlocked)
    is caught up after the commit: owned by the receiver; one with the receiver goes."""
    priya, priya_id = await _signup(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    anita = await _person(app, "anita@x.io")
    chen = await _person(app, "chen@x.io")
    for uid in (rahul, anita, chen):
        await _join(app, priya_id, uid)
    pid = await _employee(app, rahul, "Helper")
    await _share(app, rahul, "agent", pid)
    real = handover.catch_up_shares
    late: list[str] = []

    async def racing(sessionmaker, giver_id, receiver_id, project_ids, skill_ids):
        async with sessionmaker() as db:
            for audience in (chen, anita):
                row = Share(
                    kind="agent", thing_id=pid, owner_id=rahul, audience_kind="person",
                    audience_id=audience, level="edit", created_by=rahul,
                )  # fmt: skip
                db.add(row)
                await db.flush()
                late.append(row.id)
            await db.commit()
        async with sessionmaker() as db:  # still the giver's: it reaches nobody until caught up
            reaching = access.reaching_shares(await db.get(User, chen), "agent")
            assert not set(late) & set(await db.scalars(reaching.with_only_columns(Share.id)))
            assert (
                await access.share_level(db, await db.get(User, chen), "agent", anita, pid) == "use"
            )
        await real(sessionmaker, giver_id, receiver_id, project_ids, skill_ids)

    monkeypatch.setattr(handover, "catch_up_shares", racing)
    try:
        r = await priya.post(
            f"/api/organisation/members/{rahul}/handover",
            json={"to_user_id": anita, "project_ids": [pid], "skill_ids": []},
        )
        assert r.status_code == 200, r.text
    finally:
        await priya.aclose()
    async with app.state.sessionmaker() as db:
        to_chen, to_anita = await db.get(Share, late[0]), await db.get(Share, late[1])
        assert (to_chen.owner_id, to_chen.created_by) == (anita, anita)
        assert to_anita is None
        owners = set(await db.scalars(select(Share.owner_id).where(Share.thing_id == pid)))
        assert owners == {anita}


async def test_work_started_just_before_the_lock_is_refused(app, monkeypatch):
    """The in-flight check runs under the projects' row lock (the one a turn, an improver run
    or a team build takes to start): a turn committed just before the lock is seen."""
    ids = await _org(app)
    pid = await _employee(app, ids["rahul"], "Helper")
    await _share(app, ids["rahul"], "agent", pid)
    real = handover._lock_projects

    async def turn_starts_first(db, project_ids):
        async with app.state.sessionmaker() as other:
            other.add(BuilderTurn(project_id=pid, owner_id=ids["rahul"], input_json="{}"))
            await other.commit()
        return await real(db, project_ids)

    monkeypatch.setattr(handover, "_lock_projects", turn_starts_first)
    with pytest.raises(OrgError) as e:
        await _hand_over(app, ids["priya"], ids["rahul"], ids["anita"], [pid])
    assert (e.value.status, e.value.detail) == (409, handover.being_changed("Helper"))
    async with app.state.sessionmaker() as db:
        assert (await db.get(Project, pid)).owner_id == ids["rahul"]


async def test_handover_refused_while_a_team_build_runs(app):
    ids = await _org(app)
    lead = await _employee(app, ids["rahul"], "Lead")
    await _share(app, ids["rahul"], "agent", lead)
    async with app.state.sessionmaker() as db:
        db.add(TeamBuild(lead_project_id=lead, owner_id=ids["rahul"], prd_version=1))
        await db.commit()  # status defaults to building
    with pytest.raises(OrgError) as e:
        await _hand_over(app, ids["priya"], ids["rahul"], ids["anita"], [lead])
    assert (e.value.status, e.value.detail) == (409, handover.being_changed("Lead"))


async def test_a_failed_share_catch_up_still_answers_and_cleans_up(app, monkeypatch, caplog):
    """The handover is committed: a failing catch-up is logged, the answer is still a success,
    and the after-steps (previews, redeploy) still run."""
    from zerolag.orgs import routes as org_routes

    priya, priya_id = await _signup(app, "priya@x.io")
    rahul = await _person(app, "rahul@x.io")
    anita = await _person(app, "anita@x.io")
    for uid in (rahul, anita):
        await _join(app, priya_id, uid)
    pid = await _employee(app, rahul, "Helper")
    await _share(app, rahul, "agent", pid)

    async def broken(*_a, **_k):
        raise RuntimeError("db went away")

    ran: list[tuple[str, list[str]]] = []

    async def after(_app, giver_id, project_ids):
        ran.append((giver_id, project_ids))

    monkeypatch.setattr(handover, "catch_up_shares", broken)
    monkeypatch.setattr(org_routes, "_after_handover", after)
    try:
        with caplog.at_level("ERROR", logger="zerolag.orgs.routes"):
            r = await priya.post(
                f"/api/organisation/members/{rahul}/handover",
                json={"to_user_id": anita, "project_ids": [pid], "skill_ids": []},
            )
    finally:
        await priya.aclose()
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Handed over to anita@x.io."
    assert ran == [(rahul, [pid])]
    assert any("catch up" in rec.getMessage() for rec in caplog.records)


async def test_a_share_reaches_people_only_while_its_owner_owns_the_thing(app):
    """An agent or skill share whose owner no longer owns the thing reaches nobody; the
    owner's own shares still do."""
    ids = await _org(app)
    pid = await _agent(app, ids["rahul"], "Helper")
    sid = await _skill(app, ids["rahul"], "tidy")
    await _share(app, ids["rahul"], "agent", pid)
    await _share(app, ids["rahul"], "skill", sid)
    async with app.state.sessionmaker() as db:
        chen = await db.get(User, ids["chen"])
        assert await access.share_level(db, chen, "agent", ids["rahul"], pid) == "use"
        assert await access.share_level(db, chen, "skill", ids["rahul"], sid) == "use"
        # The things change hands but the shares stay with the old owner.
        (await db.get(Project, pid)).owner_id = ids["anita"]
        (await db.get(Skill, sid)).owner_id = ids["anita"]
        await db.flush()
        assert await access.share_level(db, chen, "agent", ids["anita"], pid) is None
        assert await access.share_level(db, chen, "skill", ids["anita"], sid) is None
        assert pid not in await access.visible_ids(db, chen, "agent")
        assert sid not in await access.visible_ids(db, chen, "skill")


async def test_handover_leaves_memory_and_connection_shares(app):
    """Only agent and skill shares move: the giver's memory and connection shares (and a
    connection share's approver) stay theirs."""
    ids = await _org(app)
    pid = await _agent(app, ids["rahul"], "Helper")
    await _share(app, ids["rahul"], "agent", pid)
    async with app.state.sessionmaker() as db:
        org_id = (await orgs.membership(db, ids["rahul"])).org_id
        rows = [
            Share(
                kind="memory", thing_id=new_id("mem"), owner_id=ids["rahul"],
                audience_kind="organisation", audience_id=org_id, level="use",
                created_by=ids["rahul"],
            ),
            Share(
                kind="connection", thing_id=new_id("con"), owner_id=ids["rahul"],
                audience_kind="organisation", audience_id=org_id, level="act",
                approver_id=ids["chen"], created_by=ids["rahul"],
            ),
        ]  # fmt: skip
        db.add_all(rows)
        await db.commit()
        kept = [r.id for r in rows]
    await _leave(app, ids["rahul"])
    await _hand_over(app, ids["priya"], ids["rahul"], ids["anita"], [pid])
    async with app.state.sessionmaker() as db:
        memory, connection = await db.get(Share, kept[0]), await db.get(Share, kept[1])
        assert (memory.owner_id, memory.created_by) == (ids["rahul"], ids["rahul"])
        assert (connection.owner_id, connection.approver_id) == (ids["rahul"], ids["chen"])
