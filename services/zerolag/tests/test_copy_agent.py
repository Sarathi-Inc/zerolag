"""Level 10 plan 2c, Task 1: making your own copy of a shared agent or AI employee.

Priya owns the agent and shares it with her organisation; Rahul, a member, copies it. The copy
is Rahul's: a new project with its own identity, the plan (routines off, apps waiting for his
own connections), the skills he can use and the build's own test cases. None of Priya's
private things come with it, and what was left out is listed back to him.
"""

import copy
from datetime import UTC, datetime

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import String, func, or_, select
from test_builder_employees import employee_prd
from test_builder_loop import PW
from test_generate_build import CASES, GOOD_PROMPT, PRD, done, settle, write
from test_generate_build import Upstream as BuildUpstream
from test_generate_build import _msg as build_msg

from zerolag.accounts.models import User
from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.config import Settings
from zerolag.connections import service as connections
from zerolag.connections.models import (
    AgentAppPermission,
    Approval,
    Connection,
    StandingPermission,
)
from zerolag.db import Base
from zerolag.employees import routines as routine_tick
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee, EmployeeRoutine, EmployeeRoutinePerson
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.handoffs.models import CanAsk
from zerolag.ids import new_id
from zerolag.knowledge.models import AgentConnection, KbGroup, KnowledgeServiceBase
from zerolag.memory.models import Memory
from zerolag.orgs import service as orgs
from zerolag.orgs import shares
from zerolag.outside.models import EmployeeKey
from zerolag.proxy.metering import UsageEvent
from zerolag.skills import library
from zerolag.skills.format import ParsedSkill
from zerolag.skills.models import Skill, SkillVersion
from zerolag.versions import cases as saved
from zerolag.versions.models import AgentVersion, CaseRun, SavedCase
from zerolag_knowledge.models import Base as KnowledgeBaseModel
from zerolag_knowledge.models import Document, KnowledgeBase

TIER = PRD["modelTier"]
BUILD_CASE = {"example": 0, "input": "When do you open?", "checks": []}
FEEDBACK_CASE = {"example": 0, "input": "PRIV-7f3 a real caller's question", "checks": []}
NOT_SHARED_SKILL = "notes"
STARTER = "starter-copy-check"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Saved cases and feedback are sealed, so these tests' app has a key."""
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


# --- people, agents and shares ---------------------------------------------------------------


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _person(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _people(app):
    """Priya and Rahul, both in Priya's organisation."""
    priya, pid = await _person(app, "priya@x.io")
    rahul, rid = await _person(app, "rahul@x.io")
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, pid), await db.get(User, rid)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    return priya, pid, rahul, rid


async def _share(app, owner: str, project_id: str) -> None:
    async with app.state.sessionmaker() as db:
        owner_user = await db.get(User, owner)
        org_id = (await orgs.membership(db, owner)).org_id
        await shares.share(db, owner_user, "agent", project_id, "organisation", org_id)
        await db.commit()


def _stored(data: dict) -> dict:
    return PrdView.model_validate({**data, "modelTier": TIER, "version": 1}).model_dump(
        by_alias=True, mode="json"
    )


async def _starter(app) -> None:
    async with app.state.sessionmaker() as db:
        if await library.get(db, "nobody", STARTER) is None:
            skill = Skill(owner_id=None, name=STARTER, description="d", source="zerolag")
            db.add(skill)
            await db.flush()
            db.add(
                SkillVersion(
                    skill_id=skill.id, version=1, description="d", body="b", author="zerolag"
                )
            )
        await db.commit()


async def _skill(app, owner: str, name: str, body: str) -> None:
    async with app.state.sessionmaker() as db:
        parsed = ParsedSkill(name=name, description=f"{name} d", body=body, files={})
        await library.save(db, owner, parsed, source="yours")
        await db.commit()


async def _employee(app, owner: str, title: str, plan: dict) -> str:
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner, title=title, prompt="", status="ready")
        db.add(project)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner,
                version=1,
                data=_stored(plan),
                approved_at=datetime.now(UTC),
            )
        )
        await db.flush()
        await activate(db, project, 1)
        await db.commit()
        return project.id


async def _private_employee(app, priya: str) -> tuple[str, str]:
    """Priya's AI employee with every kind of thing a copy never carries, and her Writer (a
    member of its team and on its Can ask list). Returns (employee project id, writer id)."""
    await _starter(app)
    await _skill(app, priya, NOT_SHARED_SKILL, "PRIV-7f3 skill body")
    await _skill(app, priya, "drafting", "PRIV-7f3 drafting body")
    writer = await _employee(app, priya, "Writer", employee_prd(name="Writer"))
    plan = employee_prd(
        employee={**employee_prd()["employee"], "knowledgeBases": ["HR policies"]},
        team={"members": [{"role": "Writes", "why": "Drafts", "agentId": writer}], "how": "Ask"},
        skills=[
            {"name": STARTER, "version": 1},
            {"name": NOT_SHARED_SKILL, "version": 1},
            {"name": "drafting", "version": 1},
        ],
    )
    pid = await _employee(app, priya, "Inbox helper", plan)
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        project.prompt = "PRIV-7f3 Priya's first message"
        project.messages = [{"role": "user", "text": "PRIV-7f3 transcript"}]
        project.transcript = [{"role": "user", "content": "PRIV-7f3 transcript"}]
        project.auto_daily_limit = 7
        employee = await db.scalar(select(Employee).where(Employee.project_id == pid))
        employee.slug = f"priya-inbox-{new_id('s')[-6:]}"
        employee.outside_enabled = True
        employee.webhook_secret = "sealed-secret"
        db.add(EmployeeKey(employee_id=employee.id, owner_id=priya, name="k", key_hash=new_id("h")))
        db.add(
            CanAsk(employee_project_id=pid, member_project_id=writer, owner_id=priya, position=0)
        )
        db.add(Connection(owner_id=priya, provider="composio", app="gmail", status="active"))
        db.add(StandingPermission(owner_id=priya, agent_id=pid, app="gmail", action="send"))
        db.add(
            Approval(
                owner_id=priya,
                agent_id=pid,
                summary="PRIV-7f3",
                dedupe_key=new_id("d"),
                expires_at=datetime.now(UTC),
            )
        )
        db.add(
            Memory(
                owner_id=priya,
                scope="employee",
                scope_ref=pid,
                text="PRIV-7f3 memory",
                text_hash="h",
                kind="fact",
                basis="stated",
                source_kind="chat",
                source_agent_id=pid,
                status="active",
            )
        )
        db.add(
            FeedbackItem(
                project_id=pid,
                owner_id=priya,
                source="owner",
                run_id="r1",
                rating="down",
                content_ciphertext=feedback_store.seal_content({"input": "PRIV-7f3"}, settings),
            )
        )
        await saved.add_case(db, settings, pid, priya, "build", BUILD_CASE)
        await saved.add_case(db, settings, pid, priya, "feedback", FEEDBACK_CASE)
        await saved.add_case(db, settings, pid, priya, "owner", FEEDBACK_CASE | {"example": 1})
        db.add(CaseRun(project_id=pid, owner_id=priya, version_number=1, status="done"))
        db.add(
            AgentVersion(
                project_id=pid,
                owner_id=priya,
                number=2,
                prd_version=1,
                rules="PRIV-7f3 learned rule",
                kind="improve",
                summary="learned",
            )
        )
        own = KnowledgeBase(
            id=new_id("kb"), account_id=priya, name="own", level="agent", agent_id=pid
        )
        db.add(own)
        await db.flush()
        db.add(
            Document(
                id=new_id("doc"),
                kb_id=own.id,
                title="PRIV-7f3 doc",
                filename="p.pdf",
                mime="application/pdf",
                sha256="x",
                size=1,
                status="indexed",
            )
        )
        autonomy = await db.get(AgentAutonomy, pid)  # Priya's agent earned its standing
        autonomy.standing, autonomy.clean_releases = "automatic", 5
        await db.commit()
    await _share(app, priya, pid)
    return pid, writer


async def _make_copy(c: httpx.AsyncClient, pid: str) -> dict:
    r = await c.post(f"/api/agents/{pid}/copy", json={})
    assert r.status_code == 201, r.text
    return r.json()


# Columns that point at an agent (its project id) in any table.
REFS = {
    "project_id",
    "agent_id",
    "employee_project_id",
    "member_project_id",
    "team_lead_id",
    "source_agent_id",
    "scope_ref",
    "thing_id",
}
OWNERS = {"owner_id", "account_id", "user_id"}


def _tables():
    for base in (Base, KnowledgeServiceBase, KnowledgeBaseModel):
        yield from base.metadata.sorted_tables


async def _counts(db, columns: set[str], value: str) -> dict[str, int]:
    """Rows per table whose `columns` hold `value`."""
    out: dict[str, int] = {}
    for table in _tables():
        cols = [c for c in table.c if c.name in columns and isinstance(c.type, String)]
        if not cols:
            continue
        n = await db.scalar(
            select(func.count()).select_from(table).where(or_(*[c == value for c in cols]))
        )
        if n:
            out[table.fullname] = n
    return out


# What a copied AI employee is made of: its project, plan, employee, routines, threads, app
# grants, first version, deploy history, autonomy with the defaults and the build's own test
# cases.
COPY_ROWS = {
    "agent_autonomy",
    "prd_versions",
    "employees",
    "assistant_threads",
    "agent_app_permissions",
    "agent_versions",
    "agent_changes",
    "deploy_events",
    "saved_cases",
}


# --- tests -----------------------------------------------------------------------------------


async def test_copy_belongs_to_copier_with_fresh_identity(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    pid, _writer = await _private_employee(app, priya)
    out = await _make_copy(rahul_c, pid)
    new = out["id"]
    assert new != pid
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, new)
        source = await db.get(Project, pid)
        employee = await db.scalar(select(Employee).where(Employee.project_id == new))
        plan = await db.scalar(select(PrdVersion).where(PrdVersion.project_id == new))
        versions = (
            await db.scalars(select(AgentVersion).where(AgentVersion.project_id == new))
        ).all()
        autonomy = await db.get(AgentAutonomy, new)
    assert (project.owner_id, project.kind, project.title) == (rahul, "agent", source.title)
    assert project.status == "ready" and project.team_lead_id is None
    assert project.auto_daily_limit == 200  # the default, never the owner's setting
    assert (plan.owner_id, plan.version, plan.approved_at is not None) == (rahul, 1, True)
    assert employee.owner_id == rahul and employee.status == "active"
    # a fresh identity: no outside address, keys or webhook secret of Priya's
    assert (employee.slug, employee.outside_enabled, employee.webhook_secret) == (
        None,
        False,
        None,
    )
    assert [(v.number, v.rules) for v in versions] == [(1, "")]
    # autonomy starts from the defaults, never the owner's standing
    assert (autonomy.mode, autonomy.standing, autonomy.clean_releases) == ("earned", "suggest", 0)
    # it is Rahul's: in his list, his workspace; Priya's agent is unchanged
    mine = (await rahul_c.get(f"/api/projects/{new}")).json()
    assert mine["id"] == new
    assert (await priya_c.get(f"/api/projects/{new}")).status_code == 404
    assert (await priya_c.get(f"/api/projects/{pid}")).json()["status"] == "ready"
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_copy_never_carries_owner_private_things(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    pid, _writer = await _private_employee(app, priya)
    async with app.state.sessionmaker() as db:
        before = await _counts(db, OWNERS, rahul)
    new = (await _make_copy(rahul_c, pid))["id"]
    async with app.state.sessionmaker() as db:
        after = await _counts(db, OWNERS, rahul)
        referencing = await _counts(db, REFS, new)
        project = await db.get(Project, new)
        data = (await db.scalar(select(PrdVersion).where(PrdVersion.project_id == new))).data
        cases = (await db.scalars(select(SavedCase).where(SavedCase.project_id == new))).all()
        opened = [saved.open_case(c, app.state.settings) for c in cases]
    # every row pointing at the copy is one a copy is made of
    assert set(referencing) <= COPY_ROWS, referencing
    # and every row Rahul gained is one of the copy's own
    gained = {t for t in after if after[t] != before.get(t, 0)}
    assert gained <= COPY_ROWS | {"projects"}, gained
    # never: the transcript, the first message, the owner's settings
    assert (project.messages, project.transcript, project.prompt) == ([], [], "")
    # never: team members, the owner's knowledge, skills not shared with Rahul
    assert data.get("team") is None
    assert data["employee"]["knowledgeBases"] == []
    assert [s["name"] for s in data["skills"]] == [STARTER]
    # saved cases: the build's own only, never one from feedback or the owner's
    assert [(c.source, o) for c, o in zip(cases, opened, strict=True)] == [("build", BUILD_CASE)]
    assert "PRIV-7f3" not in str(data) + str(opened)
    for kind in (FeedbackItem, Memory, Approval, StandingPermission, Connection, CanAsk):
        async with app.state.sessionmaker() as db:
            rows = (await db.scalars(select(kind).where(kind.owner_id == rahul))).all()
        assert rows == [], kind
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_copy_lists_what_was_dropped(app, kdb):
    priya_c, priya, rahul_c, _rahul = await _people(app)
    pid, _writer = await _private_employee(app, priya)
    out = await _make_copy(rahul_c, pid)
    assert out["notCopied"] == [
        "its own documents",
        "the owner's knowledge",
        "2 skills not shared with you",
        "team members",
        "the agents it can ask",
    ]
    # a plain one leaves nothing out
    plain = await _employee(app, priya, "Plain", employee_prd(name="Plain"))
    await _share(app, priya, plain)
    assert (await _make_copy(rahul_c, plain))["notCopied"] == []
    # one skill: said in the singular
    await _starter(app)
    one = await _employee(
        app, priya, "One", employee_prd(skills=[{"name": NOT_SHARED_SKILL, "version": 1}])
    )
    await _share(app, priya, one)
    assert (await _make_copy(rahul_c, one))["notCopied"] == ["1 skill not shared with you"]
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_copied_employee_routines_off_and_apps_not_granted_until_connected(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    pid, _writer = await _private_employee(app, priya)
    new = (await _make_copy(rahul_c, pid))["id"]
    async with app.state.sessionmaker() as db:
        employee = await db.scalar(select(Employee).where(Employee.project_id == new))
        routines = (
            await db.scalars(
                select(EmployeeRoutine).where(EmployeeRoutine.employee_id == employee.id)
            )
        ).all()
        people = (
            await db.scalars(
                select(EmployeeRoutinePerson).where(
                    EmployeeRoutinePerson.routine_id.in_([r.id for r in routines])
                )
            )
        ).all()
        grants = (
            await db.scalars(select(AgentAppPermission).where(AgentAppPermission.agent_id == new))
        ).all()
        standing = (
            await db.scalars(select(StandingPermission).where(StandingPermission.agent_id == new))
        ).all()
        his_gmail = await connections.connection_for(db, rahul, "gmail")
        her_gmail = await connections.connection_for(db, priya, "gmail")
    # the routine definitions came, each one off until Rahul turns it on
    assert [(r.key, r.enabled) for r in routines] == [("weekly_summary", False)]
    assert people == []
    due = await routine_tick._due(app, datetime.now(UTC))
    assert not {r.id for r in routines} & {d[0] for d in due}
    # the plan's apps, with no standing permission: each acts only through Rahul's own
    # connection, which he hasn't made
    assert [(g.app, g.actions) for g in grants] == [("gmail", None)]
    assert standing == []
    assert his_gmail is None and connections.refusal_for(his_gmail) == connections.NOT_CONNECTED
    assert her_gmail is not None and her_gmail.owner_id == priya
    # turning a routine on is his to do
    r = await rahul_c.post(
        f"/api/employees/routines/{routines[0].id}/enabled", json={"enabled": True}
    )
    assert r.status_code == 200, r.text
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_copy_of_chat_agent_builds_on_copier_account(app, kdb, upstream_mock):
    up = BuildUpstream(
        upstream_mock,
        build_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        build_msg([done()]),
    )
    priya_c, priya, rahul_c, rahul = await _people(app)
    data = copy.deepcopy(PRD)
    async with app.state.sessionmaker() as db:
        source = Project(owner_id=priya, title="Refund helper", prompt="PRIV", status="ready")
        db.add(source)
        await db.flush()
        db.add(
            PrdVersion(
                project_id=source.id,
                owner_id=priya,
                version=1,
                data=PrdView.model_validate(data).model_dump(by_alias=True, mode="json"),
                approved_at=datetime.now(UTC),
            )
        )
        await saved.add_case(db, app.state.settings, source.id, priya, "build", BUILD_CASE)
        await db.commit()
        pid = source.id
    await _share(app, priya, pid)
    out = await _make_copy(rahul_c, pid)
    new = out["id"]
    assert out["notCopied"] == []
    await settle()
    assert up.builder_bodies  # the build ran
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, new)
        build = await db.scalar(select(Build).where(Build.project_id == new))
        events = (await db.scalars(select(UsageEvent))).all()
        sources = sorted(
            (await db.scalars(select(SavedCase.source).where(SavedCase.project_id == new))).all()
        )
        theirs = await db.scalar(select(func.count()).where(Build.project_id == pid))
    assert project.owner_id == rahul and project.status == "ready"
    assert build.owner_id == rahul and build.status == "ready"
    # Rahul pays: every model call of the build is on his account
    assert events and {e.owner_id for e in events} == {rahul}
    assert sources and set(sources) == {"build"}
    assert theirs == 0  # Priya's agent isn't built again
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_no_access_404(app, kdb):
    priya_c, priya, rahul_c, _rahul = await _people(app)
    stranger, _ = await _person(app, "sam@y.io")
    pid = await _employee(app, priya, "Unshared", employee_prd())
    # a colleague without a share, and a stranger, find nothing
    for c in (rahul_c, stranger):
        r = await c.post(f"/api/agents/{pid}/copy", json={})
        assert (r.status_code, r.json()) == (404, {"detail": "Not found"})
    r = await rahul_c.post("/api/agents/prj_missing/copy", json={})
    assert r.status_code == 404
    async with app.state.sessionmaker() as db:
        n = await db.scalar(
            select(func.count()).select_from(Project).where(Project.title == "Unshared")
        )
    assert n == 1
    for c in (priya_c, rahul_c, stranger):
        await c.aclose()


async def test_pinned_skill_kept_only_if_copier_can_use_it(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    await _starter(app)
    await _skill(app, priya, NOT_SHARED_SKILL, "Priya's notes")
    # Rahul's own skill of the same name is a different skill: the pin isn't his to keep
    await _skill(app, rahul, NOT_SHARED_SKILL, "Rahul's notes")
    pins = [{"name": STARTER, "version": 1}, {"name": NOT_SHARED_SKILL, "version": 1}]
    pid = await _employee(app, priya, "Pinned", employee_prd(skills=pins))
    await _share(app, priya, pid)
    out = await _make_copy(rahul_c, pid)
    async with app.state.sessionmaker() as db:
        data = (await db.scalar(select(PrdVersion).where(PrdVersion.project_id == out["id"]))).data
    assert data["skills"] == [{"name": STARTER, "version": 1}]
    assert out["notCopied"] == ["1 skill not shared with you"]
    # Priya copying her own agent keeps her own skill
    mine = await _make_copy(priya_c, pid)
    async with app.state.sessionmaker() as db:
        data = (await db.scalar(select(PrdVersion).where(PrdVersion.project_id == mine["id"]))).data
    assert data["skills"] == pins and mine["notCopied"] == []
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_pinned_shared_skill_kept_when_shared_with_copier(app, kdb):
    priya_c, priya, rahul_c, _rahul = await _people(app)
    cora_c, cora = await _person(app, "cora@x.io")
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, priya), await db.get(User, cora)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    await _skill(app, priya, "brief", "Priya's brief")
    await _skill(app, cora, "cora-only", "Cora's text")
    async with app.state.sessionmaker() as db:
        org_id = (await orgs.membership(db, priya)).org_id
        brief = await library.get(db, priya, "brief")
        await shares.share(db, await db.get(User, priya), "skill", brief.id, "organisation", org_id)
        mine = await library.get(db, cora, "cora-only")
        # Cora's skill reaches Priya alone (a co-editor), never Rahul
        await shares.share(db, await db.get(User, cora), "skill", mine.id, "person", priya, "edit")
        await db.commit()
    pins = [
        {"name": "brief", "version": 1},
        {"name": "cora-only", "version": 1, "ownerId": cora},
    ]
    pid = await _employee(app, priya, "Pinned", employee_prd(skills=pins))
    await _share(app, priya, pid)
    out = await _make_copy(rahul_c, pid)
    async with app.state.sessionmaker() as db:
        data = (await db.scalar(select(PrdVersion).where(PrdVersion.project_id == out["id"]))).data
    # Priya's skill, shared with Rahul, stays pinned to her library; Cora's is left out
    assert data["skills"] == [{"name": "brief", "version": 1, "ownerId": priya}]
    assert out["notCopied"] == ["1 skill not shared with you"]
    for c in (priya_c, rahul_c, cora_c):
        await c.aclose()


async def test_helper_mode_collaborator_cannot_copy_but_shares_and_coeditors_can(app, kdb):
    from zerolag.sharing.models import ProjectCollaborator

    priya_c, priya, rahul_c, _rahul = await _people(app)
    helper, hid = await _person(app, "helper@outside.io")
    coeditor_c, coeditor = await _person(app, "cora@x.io")
    async with app.state.sessionmaker() as db:
        admin, user = await db.get(User, priya), await db.get(User, coeditor)
        invite = await orgs.invite(db, admin, user.email, "member")
        await orgs.accept(db, user, invite.id)
        await db.commit()
    pid = await _employee(app, priya, "Helped", employee_prd())
    async with app.state.sessionmaker() as db:
        db.add(ProjectCollaborator(project_id=pid, user_id=hid, added_by=priya))
        await db.commit()
    # an outside collaborator (helper mode) finds nothing to copy, and nothing is made
    r = await helper.post(f"/api/agents/{pid}/copy", json={})
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})
    async with app.state.sessionmaker() as db:
        made = await db.scalar(select(func.count()).where(Project.owner_id == hid))
    assert made == 0
    # a co-editor (an edit share) and a colleague the agent is shared with (use) copy it
    r = await priya_c.post(f"/api/agents/{pid}/coeditors", json={"email": "cora@x.io"})
    assert r.status_code == 201, r.text
    assert (await coeditor_c.post(f"/api/agents/{pid}/copy", json={})).status_code == 201
    await _share(app, priya, pid)
    assert (await rahul_c.post(f"/api/agents/{pid}/copy", json={})).status_code == 201
    for c in (priya_c, rahul_c, helper, coeditor_c):
        await c.aclose()


async def test_disabled_owners_agent_cannot_be_copied(app, kdb):
    priya_c, priya, rahul_c, _rahul = await _people(app)
    pid = await _employee(app, priya, "Disabled owner's", employee_prd())
    await _share(app, priya, pid)
    async with app.state.sessionmaker() as db:
        (await db.get(User, priya)).disabled_at = datetime.now(UTC)
        await db.commit()
    r = await rahul_c.post(f"/api/agents/{pid}/copy", json={})
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})
    async with app.state.sessionmaker() as db:
        n = await db.scalar(
            select(func.count()).select_from(Project).where(Project.title == "Disabled owner's")
        )
    assert n == 1
    await priya_c.aclose()
    await rahul_c.aclose()


# --- collections (Level 10 plan 3) -----------------------------------------------------------


async def _group_collection(app, creator: str, name: str, department_id: str | None) -> str:
    """A company (`department_id` None) or department collection of `creator`'s organisation,
    with one indexed document."""
    async with app.state.sessionmaker() as db:
        kb = KnowledgeBase(id=new_id("kb"), account_id=creator, name=name, level="company")
        db.add(kb)
        await db.flush()
        db.add(
            KbGroup(
                kb_id=kb.id,
                org_id=(await orgs.membership(db, creator)).org_id,
                department_id=department_id,
                created_by=creator,
            )
        )
        db.add(
            Document(
                id=new_id("doc"),
                kb_id=kb.id,
                title=f"PRIV-7f3 {name}",
                filename="d.txt",
                mime="text/plain",
                sha256=new_id("h"),
                size=1,
                status="indexed",
            )
        )
        await db.commit()
        return kb.id


async def _employee_with_collections(app, priya: str) -> tuple[str, str, str]:
    """Priya's shared AI employee connected to the company's Handbook (Rahul reads it) and the
    Finance department's Prices (Priya is in Finance, Rahul isn't). (pid, handbook, prices)."""
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, priya)
        finance = await orgs.create_department(db, owner, "Finance")
        await orgs.set_department_members(db, owner, finance.id, [priya])
        await db.commit()
        finance_id = finance.id
    handbook = await _group_collection(app, priya, "Handbook", None)
    prices = await _group_collection(app, priya, "Prices", finance_id)
    plan = employee_prd(
        employee={**employee_prd()["employee"], "knowledgeBases": ["Handbook", "Prices"]}
    )
    pid = await _employee(app, priya, "Answers", plan)
    async with app.state.sessionmaker() as db:
        connected = set(
            await db.scalars(select(AgentConnection.kb_id).where(AgentConnection.agent_id == pid))
        )
    assert connected == {handbook, prices}
    await _share(app, priya, pid)
    return pid, handbook, prices


async def test_copy_connects_only_collections_the_copier_can_read(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    pid, handbook, prices = await _employee_with_collections(app, priya)
    async with app.state.sessionmaker() as db:
        before = await _counts(db, OWNERS, rahul)
    out = await _make_copy(rahul_c, pid)
    new = out["id"]
    # the department collection Rahul isn't in is the owner's knowledge, left behind
    assert out["notCopied"] == ["the owner's knowledge"]
    async with app.state.sessionmaker() as db:
        connections = (
            await db.execute(
                select(AgentConnection.kb_id, AgentConnection.enabled).where(
                    AgentConnection.agent_id == new
                )
            )
        ).all()
        data = (await db.scalar(select(PrdVersion).where(PrdVersion.project_id == new))).data
        after = await _counts(db, OWNERS, rahul)
        referencing = await _counts(db, REFS, new)
        made = (
            await db.scalars(select(KnowledgeBase).where(KnowledgeBase.account_id == rahul))
        ).all()
    # the company collection he reads is connected to his copy, and named in its plan
    assert connections == [(handbook, True)]
    assert prices not in {kb for kb, _ in connections}
    assert data["employee"]["knowledgeBases"] == ["Handbook"]
    assert "Prices" not in str(data) and "PRIV-7f3" not in str(data)
    # nothing else: no collection made for him, no other row pointing at the copy
    assert made == []
    assert set(referencing) <= COPY_ROWS | {"knowledge.agent_connections"}, referencing
    assert referencing.get("knowledge.agent_connections") == 1
    gained = {t for t in after if after[t] != before.get(t, 0)}
    assert gained <= COPY_ROWS | {"projects"}, gained
    await priya_c.aclose()
    await rahul_c.aclose()


async def test_copy_by_department_member_keeps_department_collection(app, kdb):
    priya_c, priya, rahul_c, rahul = await _people(app)
    pid, handbook, prices = await _employee_with_collections(app, priya)
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, priya)
        finance = await db.scalar(select(KbGroup.department_id).where(KbGroup.kb_id == prices))
        await orgs.set_department_members(db, owner, finance, [priya, rahul])
        await db.commit()
    out = await _make_copy(rahul_c, pid)
    assert out["notCopied"] == []
    async with app.state.sessionmaker() as db:
        connected = set(
            await db.scalars(
                select(AgentConnection.kb_id).where(AgentConnection.agent_id == out["id"])
            )
        )
    assert connected == {handbook, prices}
    await priya_c.aclose()
    await rahul_c.aclose()
