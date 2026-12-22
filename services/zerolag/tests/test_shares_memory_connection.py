"""Shares learn two more kinds: a memory fact (use only) and an app connection (read, draft,
act, with an optional approver in the owner's organisation). Agent and skill shares keep
their levels."""

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.connections.models import Connection
from zerolag.memory import checks
from zerolag.memory.models import Memory
from zerolag.orgs import service, shares
from zerolag.orgs.access import can, connection_approver, share_level, visible_ids
from zerolag.orgs.service import OrgError
from zerolag.skills.models import Skill

APPROVER_NOT_IN_ORG = "The approver must be in your organisation."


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


async def _colleague(db, owner: User, email: str) -> User:
    u = await _user(db, email)
    inv = await service.invite(db, owner, email, "member")
    await service.accept(db, u, inv.id)
    return u


async def _org(db, user: User) -> str:
    return (await service.membership(db, user.id)).org_id


async def _fact(db, owner: User, text: str = "Prefers short replies", **kw) -> Memory:
    base = {
        "kind": "fact",
        "applies_to": "always",
        "basis": "stated",
        "source_kind": "chat",
        "status": "active",
    }
    m = Memory(owner_id=owner.id, text=text, text_hash=checks.text_hash(text), **(base | kw))
    db.add(m)
    await db.flush()
    return m


async def _connection(db, owner: User, status: str = "active") -> Connection:
    c = Connection(owner_id=owner.id, provider="composio", app="gmail", status=status)
    db.add(c)
    await db.flush()
    return c


async def _allowed(db, user: User, kind: str, owner: User, thing_id: str, actions) -> set[str]:
    return {a for a in actions if await can(db, user, a, kind, owner.id, thing_id)}


async def test_memory_share_use_only(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    m = await _fact(db, priya)
    org = await _org(db, priya)
    assert await visible_ids(db, rahul, "memory") == {}
    await shares.share(db, priya, "memory", m.id, "organisation", org)
    assert await _allowed(db, rahul, "memory", priya, m.id, ("use", "edit", "manage")) == {"use"}
    assert await share_level(db, rahul, "memory", priya.id, m.id) == "use"
    assert await share_level(db, priya, "memory", priya.id, m.id) == "owner"
    assert await visible_ids(db, rahul, "memory") == {m.id: "use"}
    # a fact is never shared to edit, at a connection level, or with one person
    for level in ("edit", "read", "act"):
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, "memory", m.id, "organisation", org, level)
        assert e.value.status == 404
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "memory", m.id, "person", rahul.id, "use")
    assert e.value.status == 404
    # only the fact's owner shares it
    other = await _fact(db, rahul, "Likes tea")
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "memory", other.id, "organisation", org)
    assert e.value.status == 404
    # and an approver is about connections only
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "memory", m.id, "organisation", org, "use", rahul.id)
    assert e.value.status == 404


async def test_connection_levels_cover(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    c = await _connection(db, priya)
    org = await _org(db, priya)
    actions = ("read", "draft", "act", "use", "edit", "manage")
    expected = {
        "read": {"read"},
        "draft": {"read", "draft"},
        "act": {"read", "draft", "act"},
    }
    for level, covers in expected.items():
        row = await shares.share(db, priya, "connection", c.id, "organisation", org, level)
        assert row.level == level
        assert await _allowed(db, rahul, "connection", priya, c.id, actions) == covers
        assert await share_level(db, rahul, "connection", priya.id, c.id) == level
    # the highest level of the shares that reach a person wins
    await shares.share(db, priya, "connection", c.id, "organisation", org, "read")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    await shares.share(db, priya, "connection", c.id, "department", sales.id, "act")
    assert await visible_ids(db, rahul, "connection") == {c.id: "act"}
    assert await visible_ids(db, sam, "connection") == {c.id: "read"}
    assert await share_level(db, rahul, "connection", priya.id, c.id) == "act"
    # no use/edit level, and never one person
    for level in ("use", "edit"):
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, "connection", c.id, "organisation", org, level)
        assert e.value.status == 404
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "connection", c.id, "person", rahul.id, "act")
    assert e.value.status == 404
    # only the connection's owner shares it
    theirs = await _connection(db, rahul)
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "connection", theirs.id, "organisation", org, "read")
    assert e.value.status == 404


async def test_approver_must_be_same_org_422(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    stranger = await _user(db, "stranger@x.io")
    c = await _connection(db, priya)
    org = await _org(db, priya)
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "connection", c.id, "organisation", org, "act", stranger.id)
    assert (e.value.status, e.value.detail) == (422, APPROVER_NOT_IN_ORG)
    with pytest.raises(OrgError) as e:
        await shares.share(db, priya, "connection", c.id, "organisation", org, "act", "usr_nobody")
    assert (e.value.status, e.value.detail) == (422, APPROVER_NOT_IN_ORG)
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act", rahul.id)
    assert row.approver_id == rahul.id
    assert await connection_approver(db, row) == rahul.id
    # sharing again sets the approver anew; naming yourself (Me) is the same as none
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act", priya.id)
    assert row.approver_id is None
    assert await connection_approver(db, row) == priya.id
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act", rahul.id)
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act")
    assert row.approver_id is None


async def test_approver_falls_back_to_owner_after_leaving(kdb, db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    c = await _connection(db, priya)
    org = await _org(db, priya)
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act", rahul.id)
    assert await connection_approver(db, row) == rahul.id
    await service.leave(db, rahul)
    assert await connection_approver(db, row) == priya.id
    # a disabled approver doesn't decide either
    row = await shares.share(db, priya, "connection", c.id, "organisation", org, "act", sam.id)
    assert await connection_approver(db, row) == sam.id
    sam.disabled_at = datetime.now(UTC)
    await db.flush()
    assert await connection_approver(db, row) == priya.id


async def test_live_memory_rules(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    m = await _fact(db, priya)
    await shares.share(db, priya, "memory", m.id, "organisation", await _org(db, priya))

    async def reaches() -> bool:
        await db.flush()
        return m.id in await visible_ids(db, rahul, "memory") and await can(
            db, rahul, "use", "memory", priya.id, m.id
        )

    assert await reaches()
    changes = [
        (m, "status", "waiting"),
        (m, "status", "closed"),
        (m, "basis", "inferred"),
        (m, "sensitive", True),
        (m, "applies_to", "agent:prj_1"),
        (m, "expires_at", datetime.now(UTC) - timedelta(minutes=1)),
        (priya, "memory_enabled", False),
        (priya, "disabled_at", datetime.now(UTC)),
    ]
    for obj, field, value in changes:
        before = getattr(obj, field)
        setattr(obj, field, value)
        assert not await reaches(), field
        setattr(obj, field, before)
        assert await reaches(), field
    m.expires_at = datetime.now(UTC) + timedelta(days=1)
    assert await reaches()
    await db.delete(m)
    await db.flush()
    assert await visible_ids(db, rahul, "memory") == {}


async def test_live_connection_rules(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    c = await _connection(db, priya)
    org = await _org(db, priya)
    await shares.share(db, priya, "connection", c.id, "organisation", org, "read")

    async def reaches() -> bool:
        await db.flush()
        return c.id in await visible_ids(db, rahul, "connection")

    assert await reaches()
    for status in ("pending", "expired", "error"):
        c.status = status
        assert not await reaches(), status
    c.status = "active"
    priya.disabled_at = datetime.now(UTC)
    assert not await reaches()
    priya.disabled_at = None
    assert await reaches()
    await db.delete(c)
    await db.flush()
    assert await visible_ids(db, rahul, "connection") == {}


async def test_old_kinds_unchanged(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    org = await _org(db, priya)
    p = Project(owner_id=priya.id, kind="agent", title="T", prompt="p")
    s = Skill(owner_id=priya.id, name="tidy", description="d", source="yours")
    db.add_all([p, s])
    await db.flush()
    for kind, thing in (("agent", p.id), ("skill", s.id)):
        await shares.share(db, priya, kind, thing, "organisation", org)
        assert await _allowed(db, rahul, kind, priya, thing, ("use", "edit", "manage")) == {"use"}
        await shares.share(db, priya, kind, thing, "organisation", org, "edit")
        assert await _allowed(db, rahul, kind, priya, thing, ("use", "edit", "manage")) == {
            "use",
            "edit",
        }
        assert await visible_ids(db, rahul, kind) == {thing: "edit"}
        assert await share_level(db, rahul, kind, priya.id, thing) == "edit"
        # connection levels and approvers are not theirs
        for level in ("read", "draft", "act"):
            with pytest.raises(OrgError) as e:
                await shares.share(db, priya, kind, thing, "organisation", org, level)
            assert e.value.status == 404
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, kind, thing, "organisation", org, "use", rahul.id)
        assert e.value.status == 404
        # a co-editor is still a person share at edit
        row = await shares.share(db, priya, kind, thing, "person", rahul.id, "edit")
        assert (row.audience_kind, row.level, row.approver_id) == ("person", "edit", None)
