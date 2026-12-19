"""Level 10 plan 2a, Task 7: the sharing API. The owner shares an AI employee with their
organisation or one department (one audience at a time, for use), sees who it reaches and which
knowledge it searches, and withdraws it; `/api/projects/shared` lists what is shared with you."""

import httpx
import pytest
from sqlalchemy import delete, func, select
from test_shared_employee_routes import _employee, _join, _person

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.knowledge.models import AgentConnection
from zerolag.orgs import service as orgs
from zerolag.orgs.access import visible_ids
from zerolag.orgs.models import Share
from zerolag_knowledge.models import KnowledgeBase


@pytest.fixture(autouse=True)
def _knowledge(kdb):
    """The dialog reads the knowledge the AI employee searches."""
    return kdb


async def _department(app, admin_id: str, name: str, members: list[str]) -> str:
    async with app.state.sessionmaker() as db:
        admin = await db.get(User, admin_id)
        d = await orgs.create_department(db, admin, name)
        await orgs.set_department_members(db, admin, d.id, members)
        await db.commit()
        return d.id


async def _org(app, user_id: str) -> str:
    async with app.state.sessionmaker() as db:
        return (await orgs.membership(db, user_id)).org_id


async def _rows(app) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(Share))


async def _setup(app):
    priya_c, priya = await _person(app, "priya@x.io")
    rahul_c, rahul = await _person(app, "rahul@x.io")
    await _join(app, priya, rahul)
    employee = await _employee(app, priya)
    return (priya_c, priya), (rahul_c, rahul), employee


async def _put(c: httpx.AsyncClient, pid: str, audience, **extra) -> httpx.Response:
    return await c.put(f"/api/agents/{pid}/shares", json={"audience": audience, **extra})


async def test_audience_round_trips_org_then_department_then_only_me(app):
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    sales = await _department(app, priya, "Sales", [rahul])
    org_id = await _org(app, priya)
    try:
        view = (await priya_c.get(f"/api/agents/{pid}/shares")).json()
        kinds = [(a["kind"], a["id"]) for a in view["audiences"]]
        assert kinds[0] == ("organisation", org_id)
        assert ("department", sales) in kinds
        assert all(a["name"] != "Everyone" for a in view["audiences"])  # Everyone is the org
        assert view["shares"] == []

        r = await _put(priya_c, pid, "organisation")
        assert r.status_code == 200, r.text
        (s,) = r.json()["shares"]
        assert (s["audience_kind"], s["audience_id"], s["level"]) == ("organisation", org_id, "use")
        assert (await rahul_c.get(f"/api/employees/{pid}")).json()["access"] == "use"

        r = await _put(priya_c, pid, {"department_id": sales})
        assert r.status_code == 200, r.text
        (s,) = r.json()["shares"]  # replaces the organisation share
        assert (s["audience_kind"], s["audience_id"], s["name"]) == ("department", sales, "Sales")
        assert (await priya_c.get(f"/api/agents/{pid}/shares")).json()["shares"] == [s]
        assert await _rows(app) == 1

        r = await _put(priya_c, pid, "only_me")
        assert r.status_code == 200 and r.json()["shares"] == []
        assert await _rows(app) == 0
        assert (await rahul_c.get(f"/api/employees/{pid}")).status_code == 404
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_only_the_owner_reaches_the_shares(app):
    (priya_c, _priya), (rahul_c, _rahul), employee = await _setup(app)
    pid = employee.project_id
    stranger_c, _ = await _person(app, "stranger@y.io")
    try:
        assert (await _put(priya_c, pid, "organisation")).status_code == 200
        for c in (rahul_c, stranger_c):  # a person it is shared with, and a stranger
            assert (await c.get(f"/api/agents/{pid}/shares")).status_code == 404
            assert (await _put(c, pid, "only_me")).status_code == 404
        assert await _rows(app) == 1
    finally:
        for c in (priya_c, rahul_c, stranger_c):
            await c.aclose()


async def test_only_use_is_accepted_for_now(app):
    (priya_c, _priya), (rahul_c, _), employee = await _setup(app)
    try:
        r = await _put(priya_c, employee.project_id, "organisation", level="edit")
        assert r.status_code == 400
        assert r.json()["detail"] == "For now you can share an AI employee for use only."
        assert await _rows(app) == 0
        r = await _put(priya_c, employee.project_id, "organisation", level="use")
        assert r.status_code == 200
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_another_org_department_is_not_found(app):
    (priya_c, _priya), (rahul_c, _), employee = await _setup(app)
    other_c, other = await _person(app, "other@y.io")
    theirs = await _department(app, other, "Theirs", [])
    try:
        r = await _put(priya_c, employee.project_id, {"department_id": theirs})
        assert r.status_code == 404
        assert await _rows(app) == 0
    finally:
        for c in (priya_c, rahul_c, other_c):
            await c.aclose()


async def test_only_ai_employees_are_shared_with_the_organisation(app):
    priya_c, priya = await _person(app, "priya@x.io")
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=priya, title="Chat helper", prompt="", status="ready")
        db.add(p)
        await db.commit()
        pid = p.id
    try:
        r = await _put(priya_c, pid, "organisation")
        assert r.status_code == 409
        assert (
            r.json()["detail"] == "Only AI employees can be shared with your organisation for now."
        )
    finally:
        await priya_c.aclose()


async def test_withdraw_by_owner_or_org_admin(app):
    (priya_c, _priya), (rahul_c, _rahul), employee = await _setup(app)
    pid = employee.project_id
    try:
        share_id = (await _put(priya_c, pid, "organisation")).json()["shares"][0]["id"]
        assert (await rahul_c.delete(f"/api/shares/{share_id}")).status_code == 404  # a member
        assert (await priya_c.delete(f"/api/shares/{share_id}")).status_code == 204
        assert await _rows(app) == 0
        assert (await priya_c.delete(f"/api/shares/{share_id}")).status_code == 404
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_the_dialog_names_the_knowledge_people_will_search(app):
    (priya_c, priya), (rahul_c, _), employee = await _setup(app)
    pid = employee.project_id
    async with app.state.sessionmaker() as db:
        for name, on in (("Price list", True), ("Old notes", False), ("Unattached", None)):
            kb = KnowledgeBase(id=f"kb_{name[:3].lower()}", account_id=priya, name=name)
            kb.level = "company"
            db.add(kb)
            await db.flush()
            if on is not None:
                db.add(AgentConnection(agent_id=pid, kb_id=kb.id, enabled=on))
        await db.commit()
    try:
        view = (await priya_c.get(f"/api/agents/{pid}/shares")).json()
        assert view["knowledge"] == ["Price list"]
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_shared_list_includes_use_shares_and_collaborators(app):
    (priya_c, _priya), (rahul_c, _rahul), employee = await _setup(app)
    pid = employee.project_id
    try:
        assert (await rahul_c.get("/api/projects/shared")).json() == []
        await _put(priya_c, pid, "organisation")
        (row,) = (await rahul_c.get("/api/projects/shared")).json()
        assert (row["id"], row["access"], row["ownerEmail"], row["isEmployee"]) == (
            pid,
            "use",
            "priya@x.io",
            True,
        )
        assert row["needs_you"] is False and row["runs_week"] == 0
        assert (await priya_c.get("/api/projects/shared")).json() == []  # her own
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_a_deleted_project_leaves_no_share_behind(app):
    (priya_c, _priya), (rahul_c, rahul), employee = await _setup(app)
    pid = employee.project_id
    try:
        await _put(priya_c, pid, "organisation")
        async with app.state.sessionmaker() as db:
            rahul_user = await db.get(User, rahul)
            assert await visible_ids(db, rahul_user, "agent") == {pid: "use"}
            await db.execute(delete(Employee).where(Employee.project_id == pid))
            await db.execute(delete(Project).where(Project.id == pid))
            await db.commit()
        async with app.state.sessionmaker() as db:
            rahul_user = await db.get(User, rahul)
            assert await visible_ids(db, rahul_user, "agent") == {}
        assert (await rahul_c.get("/api/projects/shared")).json() == []
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()
