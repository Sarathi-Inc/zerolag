"""Co-editors: an agent shared with one named colleague at edit level (a person share), the
10 co-editor cap, who may remove one, and that invite links are no longer made."""

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from test_generate_build import _login, _project

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.orgs import service, shares
from zerolag.orgs.access import can, share_level, visible_ids
from zerolag.orgs.models import Share
from zerolag.orgs.service import OrgError
from zerolag.sharing.models import ProjectInviteLink

NOT_IN_ORG = "Only people in your organisation can be co-editors."
TOO_MANY = "An agent can have up to 10 co-editors."
NO_LINKS = "Invite colleagues from your organisation as co-editors instead."


@pytest_asyncio.fixture
async def db(app):
    async with app.state.sessionmaker() as s:
        yield s


async def _user(db, email: str) -> User:
    u = User(email=email, password_hash="x")
    db.add(u)
    await db.flush()
    await service.create_personal_org(db, u)
    return u


async def _colleague(db, owner: User, email: str, role="member") -> User:
    u = await _user(db, email)
    inv = await service.invite(db, owner, email, role)
    await service.accept(db, u, inv.id)
    return u


async def _agent(db, owner: User) -> Project:
    p = Project(owner_id=owner.id, kind="agent", title="T", prompt="p")
    db.add(p)
    await db.flush()
    return p


async def _allowed(db, user: User, p: Project) -> set[str]:
    return {
        a for a in ("use", "edit", "manage") if await can(db, user, a, "agent", p.owner_id, p.id)
    }


async def _coeditor(db, by: User, p: Project, person: User) -> Share:
    return await shares.share(db, by, "agent", p.id, "person", person.id, "edit")


async def test_person_share_gives_edit_to_that_colleague_only(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    p = await _agent(db, priya)
    s = await _coeditor(db, priya, p, rahul)
    assert (s.audience_kind, s.audience_id, s.level) == ("person", rahul.id, "edit")
    assert await _allowed(db, rahul, p) == {"use", "edit"}
    assert await share_level(db, rahul, "agent", priya.id, p.id) == "edit"
    assert await visible_ids(db, rahul, "agent") == {p.id: "edit"}
    assert await _allowed(db, sam, p) == set()
    assert await visible_ids(db, sam, "agent") == {}
    assert await visible_ids(db, priya, "agent") == {}
    # a repeat call is a no-op
    again = await _coeditor(db, priya, p, rahul)
    assert again.id == s.id and len(await shares.shares_of(db, "agent", p.id)) == 1


async def test_person_share_needs_same_org_422(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    outsider = await _user(db, "outsider@x.io")  # their own organisation
    p = await _agent(db, priya)
    for person_id in (outsider.id, priya.id, "usr_nobody"):
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, "agent", p.id, "person", person_id, "edit")
        assert (e.value.status, e.value.detail) == (422, NOT_IN_ORG)
    assert await _allowed(db, outsider, p) == set()
    # only the owner adds a co-editor, and a co-editor is always an editor
    with pytest.raises(OrgError) as e:
        await shares.share(db, rahul, "agent", p.id, "person", rahul.id, "edit")
    assert e.value.status == 404
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "agent", p.id, "person", rahul.id, "use")
    assert e.value.status == 404
    assert await shares.shares_of(db, "agent", p.id) == []


async def test_ten_coeditors_max_409(db):
    priya = await _user(db, "priya@x.io")
    p = await _agent(db, priya)
    people = [await _colleague(db, priya, f"c{i}@x.io") for i in range(11)]
    for person in people[:10]:
        await _coeditor(db, priya, p, person)
    with pytest.raises(OrgError) as e:
        await _coeditor(db, priya, p, people[10])
    assert (e.value.status, e.value.detail) == (409, TOO_MANY)
    await _coeditor(db, priya, p, people[0])  # already one: still fine
    # an organisation share doesn't count towards the ten
    org_id = (await service.membership(db, priya.id)).org_id
    await shares.share(db, priya, "agent", p.id, "organisation", org_id)
    count = await db.scalar(
        select(func.count()).select_from(Share).where(Share.audience_kind == "person")
    )
    assert count == 10


async def test_coeditor_loses_access_on_leaving(kdb, db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io", role="admin")
    p = await _agent(db, priya)
    await _coeditor(db, priya, p, rahul)
    await _coeditor(db, priya, p, sam)
    await service.leave(db, rahul)
    assert await _allowed(db, rahul, p) == set()
    assert await visible_ids(db, rahul, "agent") == {}
    assert await _allowed(db, sam, p) == {"use", "edit"}
    # and when the owner leaves, it reaches nobody
    await service.leave(db, priya)
    assert await _allowed(db, sam, p) == set()
    assert await visible_ids(db, sam, "agent") == {}


async def test_org_admin_can_remove_a_coeditor(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    boss = await _colleague(db, priya, "boss@x.io", role="admin")
    outside_admin = await _user(db, "admin@other.io")  # admin of their own organisation
    p = await _agent(db, priya)
    s = await _coeditor(db, priya, p, rahul)
    for who in (rahul, sam, outside_admin):  # the co-editor leaves through the owner, for now
        with pytest.raises(OrgError) as e:
            await shares.withdraw(db, who, s.id)
        assert (e.value.status, e.value.detail) == (404, "Not found")
    await shares.withdraw(db, boss, s.id)
    assert await _allowed(db, rahul, p) == set()
    assert await shares.shares_of(db, "agent", p.id) == []
    # and the owner can remove one too
    s = await _coeditor(db, priya, p, sam)
    await shares.withdraw(db, priya, s.id)
    assert await _allowed(db, sam, p) == set()


async def test_new_invite_links_refused_409(app):
    owner, _oid = await _login(app)
    pid = await _project(app, _oid, status="ready")
    r = await owner.post(f"/api/projects/{pid}/invite-links", json={})
    assert (r.status_code, r.json()["detail"]) == (409, NO_LINKS)
    async with app.state.sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(ProjectInviteLink)) == 0


async def test_choosing_an_audience_keeps_the_coeditors(app, kdb):
    """The share dialog's one-audience PUT (`only_me`, organisation, department) replaces
    the audience shares only: co-editors stay, and aren't listed as an audience."""
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    async with app.state.sessionmaker() as s:
        priya = await s.get(User, oid)
        rahul = await _colleague(s, priya, "rahul@x.io")
        s.add(Employee(project_id=pid, owner_id=oid, prd_version=1, status="active"))
        await s.flush()
        await _coeditor(s, priya, await s.get(Project, pid), rahul)
        await s.commit()
    for audience in ("organisation", "only_me"):
        r = await owner.put(f"/api/agents/{pid}/shares", json={"audience": audience})
        assert r.status_code == 200, r.text
        assert all(x["audience_kind"] != "person" for x in r.json()["shares"])
    async with app.state.sessionmaker() as s:
        kinds = (await s.scalars(select(Share.audience_kind))).all()
        assert kinds == ["person"]


async def test_cap_counts_only_coeditors_still_in_the_organisation(kdb, db):
    priya = await _user(db, "priya@x.io")
    p = await _agent(db, priya)
    people = [await _colleague(db, priya, f"c{i}@x.io") for i in range(11)]
    for person in people[:10]:
        await _coeditor(db, priya, p, person)
    await service.leave(db, people[0])  # their share stays, but reaches nobody
    s = await _coeditor(db, priya, p, people[10])
    assert s.audience_id == people[10].id


async def test_person_share_is_always_edit_in_the_database(db):
    from sqlalchemy.exc import IntegrityError

    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    p = await _agent(db, priya)
    db.add(
        Share(
            kind="agent",
            thing_id=p.id,
            owner_id=priya.id,
            audience_kind="person",
            audience_id=rahul.id,
            level="use",
            created_by=priya.id,
        )
    )
    with pytest.raises(IntegrityError, match="ck_shares_person_edit"):
        await db.flush()


# --- the co-editor routes ---------------------------------------------------------------------


async def _org_people(app, owner_id: str, *emails: str) -> dict[str, User]:
    """Accounts that join the owner's organisation, by email (and an outsider of their own)."""
    out = {}
    async with app.state.sessionmaker() as s:
        priya = await s.get(User, owner_id)
        for email in emails:
            out[email] = await _colleague(s, priya, email)
        out["out@other.io"] = await _user(s, "out@other.io")
        await s.commit()
    return out


async def test_owner_adds_lists_and_removes_coeditors(kdb, app):
    from zerolag.sharing.models import ProjectCollaborator

    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    people = await _org_people(app, oid, "rahul@x.io", "sam@x.io")
    async with app.state.sessionmaker() as s:  # a collaborator from outside, from before
        s.add(ProjectCollaborator(project_id=pid, user_id=people["out@other.io"].id, added_by=oid))
        await s.commit()
    url = f"/api/agents/{pid}/coeditors"
    r = await owner.post(url, json={"email": "  Rahul@X.io "})
    assert r.status_code == 201, r.text
    [row] = r.json()["coeditors"]
    assert (row["user_id"], row["email"], row["live"]) == (
        people["rahul@x.io"].id,
        "rahul@x.io",
        True,
    )
    assert r.json()["outside"] == [{"user_id": people["out@other.io"].id, "email": "out@other.io"}]
    for email in ("out@other.io", "nobody@x.io", "not an email"):
        r = await owner.post(url, json={"email": email})
        assert (r.status_code, r.json()) == (422, {"detail": NOT_IN_ORG}), email
    r = await owner.post(url, json={"email": "sam@x.io"})
    assert [c["email"] for c in r.json()["coeditors"]] == ["rahul@x.io", "sam@x.io"]
    # one who leaves the organisation is still listed, as not live, so the owner can remove them
    async with app.state.sessionmaker() as s:
        await service.leave(s, await s.get(User, people["sam@x.io"].id))
        await s.commit()
    listed = (await owner.get(url)).json()["coeditors"]
    assert [(c["email"], c["live"]) for c in listed] == [("rahul@x.io", True), ("sam@x.io", False)]
    r = await owner.delete(f"{url}/{listed[1]['share_id']}")
    assert r.status_code == 204, r.text
    assert [c["email"] for c in (await owner.get(url)).json()["coeditors"]] == ["rahul@x.io"]
    # a share id of another agent is not found here
    other = await _project(app, oid, status="ready")
    r = await owner.delete(f"/api/agents/{other}/coeditors/{listed[0]['share_id']}")
    assert r.status_code == 404


async def test_too_many_coeditors_409_through_the_route(app):
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    emails = [f"c{i}@x.io" for i in range(11)]
    await _org_people(app, oid, *emails)
    for email in emails[:10]:
        assert (await owner.post(f"/api/agents/{pid}/coeditors", json={"email": email})).is_success
    r = await owner.post(f"/api/agents/{pid}/coeditors", json={"email": emails[10]})
    assert (r.status_code, r.json()) == (409, {"detail": TOO_MANY})


async def test_only_the_owner_manages_coeditors_and_a_coeditor_may_leave(app, kdb):
    owner, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    rahul, rid = await _login(app, "rahul@x.io")
    boss, _bid = await _login(app, "boss@x.io")
    for email, role in (("rahul@x.io", "member"), ("boss@x.io", "admin")):
        r = await owner.post("/api/organisation/invites", json={"email": email, "role": role})
        who = rahul if email.startswith("rahul") else boss
        assert (
            await who.post(f"/api/organisation/invites/{r.json()['id']}/accept", json={})
        ).is_success
    r = await owner.post(f"/api/agents/{pid}/coeditors", json={"email": "rahul@x.io"})
    share_id = r.json()["coeditors"][0]["share_id"]
    url = f"/api/agents/{pid}/coeditors"
    for who in (rahul, boss):  # the co-editor and an org admin don't list or add
        assert (await who.get(url)).status_code == 404
        assert (await who.post(url, json={"email": "boss@x.io"})).status_code == 404
    r = await boss.delete(f"/api/agents/{pid}/coeditors/me")  # not a co-editor
    assert r.status_code == 404
    assert (await rahul.delete(f"{url}/{share_id}")).status_code == 404  # only owner or admin
    assert (await rahul.get(f"/api/projects/{pid}")).status_code == 200
    r = await rahul.delete(f"/api/agents/{pid}/coeditors/me")
    assert r.status_code == 204, r.text
    assert (await rahul.get(f"/api/projects/{pid}")).status_code == 404
    assert (await owner.get(url)).json()["coeditors"] == []
    # an org admin may remove a co-editor in their organisation
    r = await owner.post(url, json={"email": "rahul@x.io"})
    share_id = r.json()["coeditors"][0]["share_id"]
    assert (await boss.delete(f"{url}/{share_id}")).status_code == 204
    async with app.state.sessionmaker() as s:
        assert not await can(s, await s.get(User, rid), "edit", "agent", oid, pid)
