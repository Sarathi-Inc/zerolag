"""Invite links, accepting them, and collaborator management over HTTP."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_generate_build import _login, _project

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
    r = await helper.post(f"/api/invites/{token}/accept", json={})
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
    seen = (await helper.get(f"/api/invites/{token}")).json()
    assert seen["state"] == "ok" and seen["message"] is None
    assert seen["projectId"] == pid and seen["agentTitle"] and seen["ownerEmail"]
    r = await helper.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()) == (200, {"projectId": pid})
    async with app.state.sessionmaker() as s:
        user = await s.get(__import__("zerolag.accounts.models", fromlist=["User"]).User, hid)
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
    r = await helper.post(f"/api/invites/{token}/accept", json={})
    assert r.status_code == 200
    links = (await owner.get(f"/api/projects/{pid}/sharing")).json()["links"]
    assert len(links) == 1


async def test_link_is_single_use(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    first, _ = await _login(app)
    assert (await first.post(f"/api/invites/{token}/accept", json={})).status_code == 200
    third, _ = await _login(app)
    assert (await third.get(f"/api/invites/{token}")).json()["state"] == "used"
    r = await third.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link has already been used.")


async def test_expired_link(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        link = await s.scalar(select(ProjectInviteLink))
        link.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await s.commit()
    other, _ = await _login(app)
    seen = (await other.get(f"/api/invites/{token}")).json()
    assert (seen["state"], seen["message"]) == ("expired", "This invite link has expired.")
    r = await other.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link has expired.")
    assert (await owner.get(f"/api/projects/{pid}/sharing")).json()["links"] == []


async def test_cancelled_link(app):
    owner, _oid, pid = await _setup(app)
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    link_id, token = r.json()["id"], r.json()["url"].rsplit("/", 1)[1]
    assert (await owner.delete(f"/api/projects/{pid}/invite-links/{link_id}")).status_code == 204
    assert (await owner.delete(f"/api/projects/{pid}/invite-links/nope")).status_code == 404
    other, _ = await _login(app)
    assert (await other.get(f"/api/invites/{token}")).json()["state"] == "cancelled"
    r = await other.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This invite link was cancelled.")


async def test_unknown_token_is_404(app):
    other, _ = await _login(app)
    r = await other.get("/api/invites/nonsense")
    assert (r.status_code, r.json()["detail"]) == (404, "This invite link isn't valid.")
    assert (await other.post("/api/invites/nonsense/accept", json={})).status_code == 404


async def test_owner_opening_own_link(app):
    owner, _oid, pid = await _setup(app)
    token = await _link(owner, pid)
    seen = (await owner.get(f"/api/invites/{token}")).json()
    assert (seen["state"], seen["message"]) == ("own", "This is your own agent.")
    r = await owner.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This is your own agent.")


async def test_employee_projects_cannot_be_shared(app):
    owner, oid, pid = await _setup(app)
    token = await _link(owner, pid)
    async with app.state.sessionmaker() as s:
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1, status="active"))
        await s.commit()
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert (r.status_code, r.json()["detail"]) == (400, "AI employees can't be shared yet.")
    other, _ = await _login(app)
    assert (await other.get(f"/api/invites/{token}")).json()["state"] == "employee"
    r = await other.post(f"/api/invites/{token}/accept", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "AI employees can't be shared yet.")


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
        from zerolag.accounts.models import User

        for i in range(10):
            u = User(email=f"c{i}@x.io", password_hash="x")
            s.add(u)
            await s.flush()
            s.add(ProjectCollaborator(project_id=pid, user_id=u.id))
        await s.commit()
    other, _ = await _login(app)
    assert (await other.get(f"/api/invites/{token}")).json()["state"] == "full"
    assert (await other.post(f"/api/invites/{token}/accept", json={})).status_code == 409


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
    assert (await client.get("/api/invites/abc")).status_code == 401
    assert (await client.post("/api/invites/abc/accept", json={})).status_code == 401
