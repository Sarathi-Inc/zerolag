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
from zerolag.knowledge.models import AgentConnection, DocumentSwitch
from zerolag.knowledge.scope import ensure_agent_kb
from zerolag.orgs import service as orgs
from zerolag.orgs.access import visible_ids
from zerolag.orgs.models import Share
from zerolag.sharing.models import ProjectCollaborator
from zerolag_knowledge.models import Document, KnowledgeBase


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


def _document(doc_id: str, kb_id: str, superseded_by: str | None) -> Document:
    return Document(
        id=doc_id,
        kb_id=kb_id,
        title=doc_id,
        filename=f"{doc_id}.txt",
        mime="text/plain",
        sha256=doc_id,
        size=1,
        status="indexed",
        superseded_by=superseded_by,
    )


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


async def test_an_agent_without_a_built_version_is_not_shared(app):
    """A chat or io agent is shared for use once it has a built version (2c); before that, and
    for a task agent (`test_shared_preview`), the owner gets a sentence."""
    priya_c, priya = await _person(app, "priya@x.io")
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=priya, title="Chat helper", prompt="", status="ready")
        db.add(p)
        await db.commit()
        pid = p.id
    try:
        r = await _put(priya_c, pid, "organisation")
        assert r.status_code == 409
        assert r.json()["detail"] == "Build the agent before you share it."
    finally:
        await priya_c.aclose()


async def test_withdraw_by_owner_not_by_a_member(app):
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


async def test_an_org_admin_who_is_not_the_owner_withdraws_a_share_to_their_org(app):
    """Rahul (a member) shares his AI employee with the organisation; Priya, its admin, may
    withdraw it although it isn't hers. Sam, another member, may not."""
    (priya_c, priya), (rahul_c, rahul), _employee_row = await _setup(app)
    sam_c, sam = await _person(app, "sam@x.io")
    await _join(app, priya, sam)
    mine = await _employee(app, rahul)
    try:
        r = await _put(rahul_c, mine.project_id, "organisation")
        assert r.status_code == 200, r.text
        share_id = r.json()["shares"][0]["id"]
        assert (await sam_c.delete(f"/api/shares/{share_id}")).status_code == 404
        assert await _rows(app) == 1
        assert (await priya_c.delete(f"/api/shares/{share_id}")).status_code == 204
        assert await _rows(app) == 0
        async with app.state.sessionmaker() as db:
            sam_user = await db.get(User, sam)
            assert await visible_ids(db, sam_user, "agent") == {}
    finally:
        for c in (priya_c, rahul_c, sam_c):
            await c.aclose()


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
        assert view["ownDocuments"] is False
        # its own documents are searchable too, once it has one (a superseded or switched-off
        # one doesn't count)
        async with app.state.sessionmaker() as db:
            kb = await ensure_agent_kb(db, priya, pid)
            for doc_id, superseded, off in (
                ("doc_old", "doc_new", False),
                ("doc_off", None, True),
            ):
                db.add(_document(doc_id, kb.id, superseded))
                if off:
                    db.add(DocumentSwitch(agent_id=pid, document_id=doc_id, enabled=False))
            await db.commit()
        view = (await priya_c.get(f"/api/agents/{pid}/shares")).json()
        assert view["ownDocuments"] is False
        async with app.state.sessionmaker() as db:
            db.add(_document("doc_new", kb.id, None))
            await db.commit()
        view = (await priya_c.get(f"/api/agents/{pid}/shares")).json()
        assert (view["knowledge"], view["ownDocuments"]) == (["Price list"], True)
    finally:
        await priya_c.aclose()
        await rahul_c.aclose()


async def test_shared_list_includes_use_shares_and_collaborators(app):
    (priya_c, priya), (rahul_c, rahul), employee = await _setup(app)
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
        assert row["runs_week"] == 0
        # a person using it sees what it is and their own runs, none of the owner's numbers
        assert set(row) == {
            "id",
            "title",
            "status",
            "ownerEmail",
            "isEmployee",
            "access",
            "runs_week",
        }
        # a collaborator's row is the full list row, as before
        async with app.state.sessionmaker() as db:
            helped = Project(owner_id=priya, title="Mailer", prompt="p", status="ready")
            db.add(helped)
            await db.flush()
            db.add(ProjectCollaborator(project_id=helped.id, user_id=rahul, added_by=priya))
            await db.commit()
        rows = {r["id"]: r for r in (await rahul_c.get("/api/projects/shared")).json()}
        assert set(rows) == {pid, helped.id}
        assert rows[helped.id]["access"] == "collaborator"
        assert {"updatedAt", "messageCount", "deployment", "needs_you"} <= set(rows[helped.id])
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
