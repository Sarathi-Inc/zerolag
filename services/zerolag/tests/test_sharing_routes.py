"""Invite links, accepting them, and collaborator management over HTTP."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from test_generate_build import _login, _project

from zerolag.accounts.models import User
from zerolag.employees.models import Employee
from zerolag.sharing.access import agent_access
from zerolag.sharing.models import ProjectCollaborator, ProjectInviteLink


async def _setup(app):
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    return owner, oid, pid


async def _link(owner, pid) -> str:
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert r.status_code == 201, r.text
    return r.json()["url"].rsplit("/", 1)[1]


async def _join(app, owner, pid):
    helper, hid = await _login(app)
    token = await _link(owner, pid)
    r = await helper.post("/api/invites/accept", json={"token": token})
    assert r.status_code == 200, r.text
    return helper, hid


async def test_owner_creates_link_and_helper_accepts(app, settings):
    owner, oid, pid = await _setup(app)
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"id", "url", "expiresAt"}
    assert body["url"].startswith(settings.studio_base_url.rstrip("/") + "/invite/")
    token = body["url"].rsplit("/", 1)[1]
    helper, hid = await _login(app)
    seen = (await helper.post("/api/invites/preview", json={"token": token})).json()
    assert seen["state"] == "ok" and seen["message"] is None
    assert seen["projectId"] == pid and seen["agentTitle"] and seen["ownerEmail"]
    r = await helper.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()) == (200, {"projectId": pid})
    async with app.state.sessionmaker() as s:
        user = await s.get(User, hid)
        access = await agent_access(pid, s, user)
        assert access.role == "collaborator" and access.scope.owner_id == oid
        stored = await s.scalar(select(ProjectInviteLink))
        assert stored.token_hash != token and stored.used_by == hid
    sharing = (await owner.get(f"/api/projects/{pid}/sharing")).json()
    assert [c["userId"] for c in sharing["collaborators"]] == [hid]
    assert set(sharing["collaborators"][0]) == {"userId", "email", "addedAt"}
    assert sharing["links"] == []


async def test_accepting_again_does_not_consume_a_new_link(app):
    owner, _oid, pid = await _setup(app)
    helper, _ = await _join(app, owner, pid)
    token = await _link(owner, pid)
    r = await helper.post("/api/invites/accept", json={"token": token})
    assert r.status_code == 200
    links = (await owner.get(f"/api/projects/{pid}/sharing")).json()["links"]
    assert len(links) == 1


async def test_link_is_single_use(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    first, _ = await _login(app)
    assert (await first.post("/api/invites/accept", json={"token": token})).status_code == 200
    third, _ = await _login(app)
    seen = (await third.post("/api/invites/preview", json={"token": token})).json()
    assert seen == {
        "state": "used",
        "message": "This invite link has already been used.",
        "agentTitle": None,
        "ownerEmail": None,
        "projectId": None,
    }
    r = await third.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link has already been used.")


async def test_expired_link(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        link = await s.scalar(select(ProjectInviteLink))
        link.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await s.commit()
    other, _ = await _login(app)
    seen = (await other.post("/api/invites/preview", json={"token": token})).json()
    assert (seen["state"], seen["message"]) == ("expired", "This invite link has expired.")
    r = await other.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link has expired.")
    assert (await owner.get(f"/api/projects/{pid}/sharing")).json()["links"] == []


async def test_cancelled_link(app):
    owner, _oid, pid = await _setup(app)
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    link_id, token = r.json()["id"], r.json()["url"].rsplit("/", 1)[1]
    assert (await owner.delete(f"/api/projects/{pid}/invite-links/{link_id}")).status_code == 204
    assert (await owner.delete(f"/api/projects/{pid}/invite-links/nope")).status_code == 404
    other, _ = await _login(app)
    assert (await other.post("/api/invites/preview", json={"token": token})).json()[
        "state"
    ] == "cancelled"
    r = await other.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link was cancelled.")


async def test_unknown_token_is_404(app):
    other, _ = await _login(app)
    r = await other.post("/api/invites/preview", json={"token": "nonsense"})
    assert (r.status_code, r.json()["detail"]) == (404, "This invite link isn't valid.")
    assert (await other.post("/api/invites/accept", json={"token": "nonsense"})).status_code == 404


async def test_owner_opening_own_link(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    seen = (await owner.post("/api/invites/preview", json={"token": token})).json()
    assert (seen["state"], seen["message"]) == ("own", "This is your own agent.")
    r = await owner.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()["detail"]) == (409, "This is your own agent.")


async def test_employee_projects_can_be_shared(app):
    """Helper mode: an AI employee is shared like any agent (a link made before it became one
    still works)."""
    owner, oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1, status="active"))
        await s.commit()
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert r.status_code == 201, r.text
    other, _ = await _login(app)
    seen = (await other.post("/api/invites/preview", json={"token": token})).json()
    assert (seen["state"], seen["message"]) == ("ok", None)
    r = await other.post("/api/invites/accept", json={"token": token})
    assert (r.status_code, r.json()) == (200, {"projectId": pid})


async def test_ten_collaborators_max(app):
    owner, _oid, pid = await _setup(app)
    for _ in range(10):
        await _join(app, owner, pid)
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This agent already has 10 collaborators.")


async def test_full_when_link_made_earlier(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        for i in range(10):
            u = User(email=f"c{i}@x.io", password_hash="x")
            s.add(u)
            await s.flush()
            s.add(ProjectCollaborator(project_id=pid, user_id=u.id))
        await s.commit()
    other, _ = await _login(app)
    assert (await other.post("/api/invites/preview", json={"token": token})).json()[
        "state"
    ] == "full"
    assert (await other.post("/api/invites/accept", json={"token": token})).status_code == 409


async def test_collaborator_can_leave_but_not_remove_others(app):
    owner, _oid, pid = await _setup(app)
    a, aid = await _join(app, owner, pid)
    _b, bid = await _join(app, owner, pid)
    r = await a.delete(f"/api/projects/{pid}/collaborators/{bid}")
    assert (r.status_code, r.json()["detail"]) == (403, "Only the agent's owner can do that.")
    assert (await a.delete(f"/api/projects/{pid}/collaborators/{aid}")).status_code == 204
    assert (await a.get(f"/api/projects/{pid}/changes")).status_code == 404
    assert (await owner.delete(f"/api/projects/{pid}/collaborators/{bid}")).status_code == 204
    assert (await owner.get(f"/api/projects/{pid}/sharing")).json()["collaborators"] == []


async def test_collaborator_cannot_manage_sharing(app):
    owner, _oid, pid = await _setup(app)
    helper, _ = await _join(app, owner, pid)
    for r in (
        await helper.post(f"/api/projects/{pid}/invite-links", json={}),
        await helper.get(f"/api/projects/{pid}/sharing"),
        await helper.delete(f"/api/projects/{pid}/invite-links/x"),
    ):
        assert (r.status_code, r.json()["detail"]) == (403, "Only the agent's owner can do that.")


async def test_stranger_sharing_routes_404(app):
    _owner, _oid, pid = await _setup(app)
    stranger, sid = await _login(app)
    for r in (
        await stranger.post(f"/api/projects/{pid}/invite-links", json={}),
        await stranger.get(f"/api/projects/{pid}/sharing"),
        await stranger.delete(f"/api/projects/{pid}/invite-links/x"),
        await stranger.delete(f"/api/projects/{pid}/collaborators/{sid}"),
    ):
        assert (r.status_code, r.json()["detail"]) == (404, "Not found")


async def test_invite_routes_need_sign_in(app, client):
    assert (await client.post("/api/invites/preview", json={"token": "abc"})).status_code == 401
    assert (await client.post("/api/invites/accept", json={"token": "abc"})).status_code == 401


async def test_dead_links_keep_agent_details_quiet(app):
    owner, _oid, pid = await _setup(app)
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    link_id, token = r.json()["id"], r.json()["url"].rsplit("/", 1)[1]
    await owner.delete(f"/api/projects/{pid}/invite-links/{link_id}")
    other, _ = await _login(app)
    seen = (await other.post("/api/invites/preview", json={"token": token})).json()
    assert seen["state"] == "cancelled"
    assert (seen["agentTitle"], seen["ownerEmail"], seen["projectId"]) == (None, None, None)


async def test_disabled_owner_link_is_invalid(app):
    owner, oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).disabled_at = datetime.now(UTC)
        await s.commit()
    other, _ = await _login(app)
    for path in ("preview", "accept"):
        r = await other.post(f"/api/invites/{path}", json={"token": token})
        assert (r.status_code, r.json()["detail"]) == (404, "This invite link isn't valid.")


async def test_concurrent_accepts_respect_the_cap(app):
    owner, _oid, pid = await _setup(app)
    for _ in range(9):
        await _join(app, owner, pid)
    a, _ = await _login(app)
    b, _ = await _login(app)
    ta, tb = await _link(owner, pid), await _link(owner, pid)
    ra, rb = await asyncio.gather(
        a.post("/api/invites/accept", json={"token": ta}),
        b.post("/api/invites/accept", json={"token": tb}),
    )
    assert sorted([ra.status_code, rb.status_code]) == [200, 409]
    async with app.state.sessionmaker() as s:
        n = await s.scalar(
            select(func.count())
            .select_from(ProjectCollaborator)
            .where(ProjectCollaborator.project_id == pid)
        )
    assert n == 10


async def test_same_user_two_links_at_once(app):
    owner, _oid, pid = await _setup(app)
    helper, hid = await _login(app)
    t1, t2 = await _link(owner, pid), await _link(owner, pid)
    r1, r2 = await asyncio.gather(
        helper.post("/api/invites/accept", json={"token": t1}),
        helper.post("/api/invites/accept", json={"token": t2}),
    )
    assert (r1.status_code, r2.status_code) == (200, 200)
    async with app.state.sessionmaker() as s:
        rows = (
            await s.scalars(select(ProjectCollaborator).where(ProjectCollaborator.user_id == hid))
        ).all()
    assert len(rows) == 1
