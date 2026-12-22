"""Collections at three levels: who may manage, edit, use and read each one, and that the SQL
select of readable collections agrees with the per-collection check."""

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from zerolag.accounts.models import User
from zerolag.knowledge.models import KbEditor, KbGroup
from zerolag.orgs import service
from zerolag.orgs.access import can_read_wiki, group_label, readable_kb_ids, wiki_level
from zerolag.orgs.models import Share
from zerolag_knowledge.models import KnowledgeBase


@pytest_asyncio.fixture
async def db(app, kdb):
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


async def _org(db, user: User) -> str:
    return (await service.membership(db, user.id)).org_id


_n = 0


async def _kb(db, owner: User, name: str = "Notes") -> KnowledgeBase:
    global _n
    _n += 1
    kb = KnowledgeBase(id=f"kb{_n}", account_id=owner.id, name=name, level="company")
    db.add(kb)
    await db.flush()
    return kb


async def _group(db, creator: User, department_id: str | None, name="Handbook") -> KnowledgeBase:
    kb = await _kb(db, creator, name)
    db.add(
        KbGroup(
            kb_id=kb.id,
            org_id=await _org(db, creator),
            department_id=department_id,
            created_by=creator.id,
        )
    )
    db.add(KbEditor(kb_id=kb.id, user_id=creator.id, added_by=creator.id))
    await db.flush()
    return kb


async def _wiki_share(db, owner: User, kb: KnowledgeBase, audience_kind: str, audience_id: str):
    db.add(
        Share(
            kind="wiki",
            thing_id=kb.id,
            owner_id=owner.id,
            audience_kind=audience_kind,
            audience_id=audience_id,
            level="use",
            created_by=owner.id,
        )
    )
    await db.flush()


async def _readable(db, user: User) -> set[str]:
    return set(await db.scalars(readable_kb_ids(user.id)))


async def test_personal_owner_manages_stranger_none(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    other = await _user(db, "other@x.io")
    kb = await _kb(db, priya)
    assert await wiki_level(db, priya, kb) == "manage"
    assert await can_read_wiki(db, priya, kb)
    assert await wiki_level(db, rahul, kb) is None
    assert await wiki_level(db, other, kb) is None
    assert not await can_read_wiki(db, rahul, kb)
    assert await group_label(db, kb.id) == ("personal", None)
    # An agent's own knowledge base is not a collection.
    agent_kb = KnowledgeBase(id="kb_agent", account_id=priya.id, name="a", level="agent")
    db.add(agent_kb)
    await db.flush()
    assert await wiki_level(db, priya, agent_kb) is None
    assert "kb_agent" not in await _readable(db, priya)


async def test_personal_shared_with_department_is_use(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    kb = await _kb(db, priya)
    await _wiki_share(db, priya, kb, "department", sales.id)
    assert await wiki_level(db, rahul, kb) == "use"
    assert await can_read_wiki(db, rahul, kb)
    assert await wiki_level(db, sam, kb) is None
    # Shared with the whole organisation: Sam too.
    await _wiki_share(db, priya, kb, "organisation", await _org(db, priya))
    assert await wiki_level(db, sam, kb) == "use"


async def test_personal_person_share_is_refused(db):
    """A collection is never shared with a person by name (its editors are `KbEditor` rows),
    nor at edit level: the database refuses both (migration 0074)."""
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    kb = await _kb(db, priya)
    for audience_kind, audience_id, level in (
        ("person", rahul.id, "edit"),
        ("organisation", await _org(db, priya), "edit"),
    ):
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    Share(
                        kind="wiki",
                        thing_id=kb.id,
                        owner_id=priya.id,
                        audience_kind=audience_kind,
                        audience_id=audience_id,
                        level=level,
                        created_by=priya.id,
                    )
                )
                await db.flush()
    assert await wiki_level(db, rahul, kb) is None
    assert kb.id not in await _readable(db, rahul)


async def test_personal_editor_is_edit(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    kb = await _kb(db, priya)
    db.add(KbEditor(kb_id=kb.id, user_id=rahul.id, added_by=priya.id))
    await db.flush()
    assert await wiki_level(db, rahul, kb) == "edit"
    assert await can_read_wiki(db, rahul, kb)
    assert kb.id in await _readable(db, rahul)
    # Once Rahul leaves the organisation, the editor row no longer counts.
    await service.leave(db, rahul)
    assert await wiki_level(db, rahul, kb) is None
    assert kb.id not in await _readable(db, rahul)


async def test_company_collection_every_member_reads(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    other = await _user(db, "other@x.io")
    kb = await _group(db, rahul, None)
    assert await wiki_level(db, rahul, kb) == "manage"
    assert await can_read_wiki(db, rahul, kb)
    assert await wiki_level(db, priya, kb) == "manage"  # an admin of the organisation
    assert await can_read_wiki(db, priya, kb)
    sam = await _colleague(db, priya, "sam@x.io")
    assert await wiki_level(db, sam, kb) == "use"
    assert await can_read_wiki(db, sam, kb)
    assert await wiki_level(db, other, kb) is None
    assert not await can_read_wiki(db, other, kb)
    assert await group_label(db, kb.id) == ("company", None)


async def test_department_collection_members_only(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id, sam.id])
    kb = await _group(db, rahul, sales.id)
    assert await wiki_level(db, rahul, kb) == "manage"
    assert await wiki_level(db, sam, kb) == "use"
    assert await can_read_wiki(db, sam, kb)
    tom = await _colleague(db, priya, "tom@x.io")
    assert await wiki_level(db, tom, kb) is None
    assert not await can_read_wiki(db, tom, kb)
    assert await group_label(db, kb.id) == ("department", "Sales")
    # The creator's personal ownership doesn't make it theirs: out of Sales, out of reach.
    await service.set_department_members(db, priya, sales.id, [sam.id])
    assert kb.id not in await _readable(db, rahul)


async def test_admin_outside_department_manages_without_reading(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    kb = await _group(db, rahul, sales.id)
    assert await wiki_level(db, priya, kb) == "manage"
    assert not await can_read_wiki(db, priya, kb)
    assert kb.id not in await _readable(db, priya)


async def test_editor_who_left_department_is_none(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    kb = await _group(db, rahul, sales.id)
    await service.set_department_members(db, priya, sales.id, [])
    # Taken out of the department, they stop being its collections' editor (the row goes) ...
    assert await db.get(KbEditor, (kb.id, rahul.id)) is None
    assert await wiki_level(db, rahul, kb) is None
    # ... and a row left over from before still gives nothing: membership decides.
    db.add(KbEditor(kb_id=kb.id, user_id=rahul.id, added_by=rahul.id))
    await db.flush()
    assert await wiki_level(db, rahul, kb) is None
    assert not await can_read_wiki(db, rahul, kb)


async def test_readable_kb_ids_matches_wiki_level(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    other = await _user(db, "other@x.io")
    sales = await service.create_department(db, priya, "Sales")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    kbs = [
        await _kb(db, priya, "p-own"),
        await _kb(db, rahul, "r-own"),
        await _kb(db, sam, "s-shared-org"),
        await _kb(db, other, "o-own"),
        await _group(db, rahul, sales.id, "sales"),
        await _group(db, sam, None, "company"),
        await _group(db, other, None, "other-company"),
        await _kb(db, priya, "p-edited"),
        await _kb(db, priya, "p-shared-sales"),
    ]
    await _wiki_share(db, sam, kbs[2], "organisation", await _org(db, sam))
    db.add(KbEditor(kb_id=kbs[7].id, user_id=sam.id, added_by=priya.id))
    db.add(KbEditor(kb_id=kbs[7].id, user_id=other.id, added_by=priya.id))  # not in the org
    await _wiki_share(db, priya, kbs[8], "department", sales.id)
    await db.flush()
    for person in (priya, rahul, sam, other):
        expected = {kb.id for kb in kbs if await can_read_wiki(db, person, kb)}
        assert await _readable(db, person) == expected, person.email
    assert await _readable(db, rahul) == {kbs[1].id, kbs[2].id, kbs[4].id, kbs[5].id, kbs[8].id}


async def test_deleted_collection_share_reaches_nobody(db):
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    kb = await _kb(db, priya)
    await _wiki_share(db, priya, kb, "organisation", await _org(db, priya))
    assert kb.id in await _readable(db, rahul)
    await db.execute(delete(KnowledgeBase).where(KnowledgeBase.id == kb.id))
    await db.flush()
    assert kb.id not in await _readable(db, rahul)
    assert (await db.scalars(select(Share.id).where(Share.thing_id == kb.id))).all()
    # A collection turned into a group one is no longer a personal one to share.
    kb2 = await _kb(db, priya)
    await _wiki_share(db, priya, kb2, "organisation", await _org(db, priya))
    db.add(KbGroup(kb_id=kb2.id, org_id="org_elsewhere", department_id=None, created_by=priya.id))
    await db.flush()
    assert kb2.id not in await _readable(db, rahul)
    assert await wiki_level(db, rahul, kb2) is None
