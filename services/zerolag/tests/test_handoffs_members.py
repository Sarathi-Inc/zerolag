"""Level 9 plan 1: who an agent may hand work to, and the Can ask routes."""

import httpx
from sqlalchemy import select
from test_commit_before_response import ProbeOnResponse, _as, _signed_up
from test_employees import _plan

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.employees.identity import activate
from zerolag.generate.models import Build
from zerolag.handoffs import members
from zerolag.handoffs.members import CanAskError
from zerolag.runtime.models import AgentRuntime
from zerolag.sharing.models import ProjectCollaborator

PW = "correct-horse-battery"


async def _user(db, email="o@example.com") -> User:
    u = User(email=email, password_hash="x")
    db.add(u)
    await db.flush()
    return u


async def _employee(db, owner, title="Emp", status="active") -> str:
    project = Project(owner_id=owner.id, title=title, prompt="", status="ready")
    db.add(project)
    await db.flush()
    db.add(
        PrdVersion(
            project_id=project.id,
            owner_id=owner.id,
            version=1,
            data={"template": "employee", "job": f"{title} job", "employee": _plan()},
        )
    )
    await db.flush()
    employee = await activate(db, project, 1)
    employee.status = status
    await db.flush()
    return project.id


async def _agent(db, owner, template="chat", deployed="running", title="Agt") -> str:
    project = Project(owner_id=owner.id, title=title, prompt="", status="ready")
    db.add(project)
    await db.flush()
    plan = {"template": template, "name": f"{title} name", "job": f"{title} job"}
    db.add(PrdVersion(project_id=project.id, owner_id=owner.id, version=1, data=plan))
    db.add(Build(project_id=project.id, owner_id=owner.id, prd_version=1, status="ready"))
    db.add(AgentRuntime(project_id=project.id, owner_id=owner.id, deployed_status=deployed))
    await db.flush()
    return project.id


async def test_delegate_members_are_owned_ready_and_typed(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        stranger = await _user(db, "x@example.com")
        e1 = await _employee(db, owner, "E1")
        e2 = await _employee(db, owner, "E2", status="paused")
        chat = await _agent(db, owner, "chat", "running", "C")
        io = await _agent(db, owner, "io", "none", "I")
        task = await _agent(db, owner, "task", "running", "T")
        theirs = await _employee(db, stranger, "X")
        await db.commit()
        found = {m.project_id: m for m in await members.members_for(db, owner.id, None)}
        assert set(found) == {e1, e2, chat, io}
        assert task not in found and theirs not in found
        assert [found[p].ready for p in (e1, e2, chat, io)] == [True, False, True, False]
        assert found[chat].kind == "agent" and found[chat].job == "C job"
        assert found[chat].name == "C name"
        assert found[e1].kind == "employee" and found[e1].job == "E1 job"


async def test_employee_members_follow_list_order(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        me = await _employee(db, owner, "Me")
        a = await _agent(db, owner, "chat", "running", "A")
        b = await _agent(db, owner, "io", "running", "B")
        c = await _employee(db, owner, "C")
        await members.set_can_ask(db, owner.id, me, [c, a, b])
        await db.commit()
        assert [m.project_id for m in await members.members_for(db, owner.id, me)] == [c, a, b]
        await members.set_can_ask(db, owner.id, me, [b, c])
        assert [m.project_id for m in await members.members_for(db, owner.id, me)] == [b, c]
        # Someone else's agents and an employee with no list are empty
        assert await members.members_for(db, owner.id, a) == []


async def test_set_can_ask_rules(app):
    async with app.state.sessionmaker() as db:
        owner = await _user(db)
        stranger = await _user(db, "x@example.com")
        me = await _employee(db, owner, "Me")
        chat = await _agent(db, owner, "chat", "none", "C")  # not ready is allowed
        task = await _agent(db, owner, "task", "running", "T")
        theirs = await _agent(db, stranger, "chat", "running", "X")
        await db.flush()

        async def refused(employee: str, ids: list[str]) -> str:
            try:
                await members.set_can_ask(db, owner.id, employee, ids)
            except CanAskError as e:
                return e.sentence
            raise AssertionError("expected a refusal")

        many = [await _agent(db, owner, "chat", "running", f"M{n}") for n in range(9)]
        assert await refused(me, many) == "An AI employee can ask at most 8 others."
        assert await refused(me, [me]) == "An AI employee can't ask itself."
        assert await refused(me, [task]) == "Long-running task agents can't be asked yet."
        assert await refused(me, [theirs]) == "That agent wasn't found."
        assert await refused(me, ["nope"]) == "That agent wasn't found."
        assert await refused(me, [chat, chat]) == "Each agent can be listed once."
        assert await refused(chat, [me]) == "That AI employee wasn't found."
        listed = await members.set_can_ask(db, owner.id, me, [chat])
        assert [(m.project_id, m.ready) for m in listed] == [(chat, False)]
        assert len(await members.set_can_ask(db, owner.id, me, many[:8])) == 8


async def _signup(app, email: str) -> tuple[httpx.AsyncClient, User]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    async with app.state.sessionmaker() as db:
        return c, await db.get(User, r.json()["id"])


async def test_routes_owner_only(app):
    owner_client, owner = await _signup(app, "own@example.com")
    helper_client, helper = await _signup(app, "helper@example.com")
    async with app.state.sessionmaker() as db:
        me = await _employee(db, owner, "Me")
        other = await _agent(db, owner, "chat", "running", "A")
        db.add(ProjectCollaborator(project_id=me, user_id=helper.id, added_by=owner.id))
        await db.commit()
    base = f"/api/employees/{me}/can-ask"
    try:
        # The collaborator (shared in) is told it doesn't exist, on every route.
        assert (await helper_client.get(base)).status_code == 404
        assert (await helper_client.put(base, json={"member_ids": [other]})).status_code == 404
        assert (await helper_client.get(f"{base}/options")).status_code == 404
        assert (await owner_client.get(base)).status_code == 200
    finally:
        await owner_client.aclose()
        await helper_client.aclose()


async def test_owner_routes_round_trip(app):
    c, owner = await _signup(app, "own@example.com")
    async with app.state.sessionmaker() as db:
        me = await _employee(db, owner, "Me")
        a = await _agent(db, owner, "chat", "running", "A")
        await _agent(db, owner, "task", "running", "T")
        await db.commit()
    base = f"/api/employees/{me}/can-ask"
    try:
        assert (await c.get(base)).json() == {"members": []}
        opts = (await c.get(f"{base}/options")).json()["members"]
        assert [m["project_id"] for m in opts] == [a]  # not itself, not the task agent
        put = await c.put(base, json={"member_ids": [a]})
        assert put.status_code == 200
        assert [m["project_id"] for m in put.json()["members"]] == [a]
        assert (await c.get(base)).json() == put.json()
        bad = await c.put(base, json={"member_ids": [me]})
        assert bad.status_code == 400
        assert bad.json()["detail"] == "An AI employee can't ask itself."
    finally:
        await c.aclose()


async def test_put_commits_before_response(app):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)
    from test_route_sweep import _make_employee

    from zerolag.employees.models import Employee

    async def listed(_: bytes) -> list[str]:
        async with _as(app, c) as raw:
            body = (await raw.get(f"/api/employees/{project_id}/can-ask")).json()
            return [m["project_id"] for m in body["members"]]

    try:
        employee_id, _routine = await _make_employee(_as(app, c))
        async with app.state.sessionmaker() as db:
            project_id = await db.scalar(
                select(Employee.project_id).where(Employee.id == employee_id)
            )
            owner = await db.get(
                User, await db.scalar(select(Employee.owner_id).where(Employee.id == employee_id))
            )
            agent = await _agent(db, owner)
            await db.commit()
        url = f"/api/employees/{project_id}/can-ask"
        probed.arm("PUT", url, listed)
        assert (await c.put(url, json={"member_ids": [agent]})).status_code == 200
        assert probed.result == [agent]
    finally:
        await c.aclose()
