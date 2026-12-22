"""Co-editors in the builder: they see only what the plan already uses (as collaborators do),
can't put the owner's other agents in a team they control, and put an AI employee's plan live
themselves; outside collaborators' changes still wait for the owner."""

import json

from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import Script, _msg, tool
from test_coeditor_access import _coedit, _colleague, _share
from test_employees import _employee, _plan
from test_generate_build import _login
from test_handoffs_members import _agent
from test_sharing_routes import _join
from test_sharing_routes_open import _shared
from test_team_builder_tools import _lead, _reuse, _team

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.tools import OWNER_ADDS_MEMBERS, dispatch
from zerolag.connections.models import Connection
from zerolag.employees.identity import activate
from zerolag.employees.models import Employee
from zerolag.ids import new_id
from zerolag.teams.build import TeamRefused, approve_team
from zerolag_knowledge.models import KnowledgeBase

OWNER_PUTS_LIVE = "Only the owner can put a change to an AI employee live. They'll see it waiting."


async def test_editor_lists_show_only_plan_things(app, kdb, upstream_mock):
    script = Script(
        upstream_mock,
        _msg(
            [
                tool("list_knowledge", {}),
                tool("list_connections", {}),
                tool("list_skills", {}),
                tool("list_agents", {}),
            ]
        ),
        _msg([{"type": "text", "text": "Done."}], "end_turn"),
    )
    _owner, oid, editor, _eid, pid = await _shared(app, _coedit)
    async with app.state.sessionmaker() as s:
        s.add(KnowledgeBase(id=new_id("kb"), account_id=oid, name="Secret ledger", level="company"))
        s.add(Connection(owner_id=oid, provider="composio", app="hubspot", status="active"))
        owner_user = await s.get(User, oid)
        await _agent(s, owner_user, "chat", "running", "Payroll checker")
        await s.commit()
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "What's there?"})
    assert r.status_code == 200, r.text
    results = json.dumps(script.bodies[1]["messages"][-1])
    assert "Secret ledger" not in results and "hubspot" not in results
    assert "Payroll checker" not in results
    assert "You have no agents yet." in results


async def test_editor_cannot_add_owners_other_agents_to_team(app):
    """A co-editor's team may keep its members and add agents they can edit themselves, never
    the owner's other agents (nor through approving the lead)."""
    owner, oid = await _login(app)
    async with app.state.sessionmaker() as db:
        owner_user = await db.get(User, oid)
        lead = await _lead(db, owner_user)
        other = await _agent(db, owner_user, "chat", "running", "Other")
        edited = await _agent(db, owner_user, "chat", "running", "Shared with them")
        await db.commit()
        lead_id = lead.id
    _editor, eid = await _colleague(app, owner)
    await _share(app, lead_id, eid)
    await _share(app, edited, eid)
    async with app.state.sessionmaker() as db:
        lead = await db.get(Project, lead_id)
        person = await db.get(User, eid)
        # the owner makes it an AI employee first (a co-editor can't)
        out = await dispatch("submit_prd", employee_prd(), db=db, project=lead, app=app)
        assert not out.is_error, out.result
        await activate(db, lead, 1)
        lead.status = "ready"
        await db.commit()

        async def submit(*members):
            out = await dispatch(
                "submit_prd",
                employee_prd(team=_team(*members)),
                db=db,
                project=lead,
                app=app,
                collaborator=True,
                editor=person,
            )
            await db.commit()
            return out

        out = await submit(_reuse(other))
        assert (out.is_error, out.result) == (True, OWNER_ADDS_MEMBERS)
        out = await submit(_reuse(edited))
        assert not out.is_error, out.result
        v = await db.scalar(
            select(PrdVersion).where(PrdVersion.project_id == lead_id, PrdVersion.version == 2)
        )
        assert v.submitted_by == "editor"
        # the owner names their other agent; the co-editor's later plan may keep it
        out = await dispatch(
            "submit_prd",
            employee_prd(team=_team(_reuse(edited), _reuse(other))),
            db=db,
            project=lead,
            app=app,
        )
        await db.commit()
        assert not out.is_error, out.result
        out = await submit(_reuse(other))
        assert not out.is_error, out.result
        # approving a lead whose team names an agent the co-editor can't edit (and the owner's
        # plan didn't have) is refused the same way
        await db.refresh(lead)
        latest = await db.scalar(
            select(PrdVersion)
            .where(PrdVersion.project_id == lead_id)
            .order_by(PrdVersion.version.desc())
            .limit(1)
        )
        try:
            await approve_team(app, db, lead, latest, editor=person, kept=set())
        except TeamRefused as exc:
            assert str(exc) == OWNER_ADDS_MEMBERS
        else:
            raise AssertionError("approve_team let a co-editor add the owner's agent")


async def _employee_shared(app, join):
    """An active AI employee (its plan stored as a builder plan) shared with a person by
    `join`: (owner, oid, person, pid)."""
    from test_generate_build import PRD

    from zerolag.builder.prd import PrdView

    owner, oid = await _login(app)
    employee = await _employee(app, oid)
    pid = employee.project_id
    data = {**employee_prd(employee=_plan()), "modelTier": PRD["modelTier"], "version": 1}
    async with app.state.sessionmaker() as s:
        v1 = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        v1.data = PrdView.model_validate(data).model_dump(by_alias=True, mode="json")
        v1.approved_at = v1.created_at
        await s.commit()
    person, uid = await join(app, owner, pid)
    return owner, oid, person, uid, pid


async def _needs_you(owner, pid) -> bool:
    rows = {p["id"]: p for p in (await owner.get("/api/projects")).json()}
    return rows[pid]["needs_you"]


SHORTER = {**_plan(), "role": {**_plan()["role"], "instructions": "Shorter summaries."}}


async def test_editor_can_put_employee_plan_live(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd(employee=SHORTER))]))
    owner, _oid, editor, eid, pid = await _employee_shared(app, _coedit)
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "Shorter, please"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(PrdVersion).where(PrdVersion.project_id == pid, PrdVersion.version == 2)
        )
    assert v2 is not None and v2.submitted_by == "editor"
    assert not await _needs_you(owner, pid)  # nothing waits for the owner
    r = await editor.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        employee = await s.scalar(select(Employee).where(Employee.project_id == pid))
    assert employee.prd_version == 2
    changes = (await owner.get(f"/api/projects/{pid}/changes")).json()
    assert any(c["actor"] == "editor" and c["actorEmail"] for c in changes["changes"]), changes
    assert eid


async def test_outside_collaborator_still_held_for_owner(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd(employee=SHORTER))]))
    owner, _oid, helper, _hid, pid = await _employee_shared(app, _join)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "Shorter, please"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        v2 = await s.scalar(
            select(PrdVersion).where(PrdVersion.project_id == pid, PrdVersion.version == 2)
        )
    assert v2 is not None and v2.submitted_by == "collaborator"
    r = await helper.post(f"/api/projects/{pid}/approve", json={})
    assert (r.status_code, r.json()) == (409, {"detail": OWNER_PUTS_LIVE})
    async with app.state.sessionmaker() as s:
        employee = await s.scalar(select(Employee).where(Employee.project_id == pid))
    assert employee.prd_version == 1
    assert await _needs_you(owner, pid)


async def test_owner_named_agents_come_from_the_owners_latest_plan(app):
    """A co-editor approving a team may keep the members the owner's latest plan names, not
    one the owner named in an older plan and dropped since (nor one a co-editor named)."""
    from types import SimpleNamespace

    from zerolag.builder.tools import owner_named_agents

    _c, oid = await _login(app)
    async with app.state.sessionmaker() as s:
        owner = SimpleNamespace(id=oid)
        dropped = await _agent(s, owner, "chat", "running", "Dropped")
        kept = await _agent(s, owner, "chat", "running", "Kept")
        theirs = await _agent(s, owner, "chat", "running", "Theirs")
        lead = Project(owner_id=oid, title="Lead", prompt="", status="prd")
        s.add(lead)
        await s.flush()
        for version, agent_id, by in (
            (1, dropped, "owner"),
            (2, kept, None),
            (3, theirs, "editor"),
        ):
            team = {"members": [{"role": "r", "why": "w", "agentId": agent_id}], "how": "h"}
            s.add(
                PrdVersion(
                    project_id=lead.id,
                    owner_id=oid,
                    version=version,
                    data={"template": "employee", "team": team},
                    submitted_by=by,
                )
            )
        await s.commit()
        assert await owner_named_agents(s, lead.id) == {kept}
