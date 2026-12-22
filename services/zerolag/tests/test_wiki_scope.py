"""Scopes read only the collections the person may see: Delegate, agents, the graph view, and
attaching collections by name."""

from types import SimpleNamespace

import pytest_asyncio
from sqlalchemy import delete, select

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.identity import attach_knowledge
from zerolag.knowledge import plan as kplan
from zerolag.knowledge import retrieval
from zerolag.knowledge.models import AgentConnection, KbEditor, KbGroup
from zerolag.knowledge.scope import scope_for_agent, scope_for_owner
from zerolag.orgs import service
from zerolag.orgs.models import DepartmentMember, Share
from zerolag_knowledge.graph import view
from zerolag_knowledge.models import (
    Chunk,
    Document,
    Entity,
    Fact,
    FactSource,
    KnowledgeBase,
    Mention,
)
from zerolag_knowledge.scope import Scope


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


def _next() -> int:
    global _n
    _n += 1
    return _n


async def _kb(db, owner: User, name: str, doc: str | None = None) -> KnowledgeBase:
    kb = KnowledgeBase(id=f"kb{_next()}", account_id=owner.id, name=name, level="company")
    db.add(kb)
    await db.flush()
    if doc:
        await _doc(db, kb, doc)
    return kb


async def _doc(db, kb: KnowledgeBase, doc_id: str) -> None:
    db.add(
        Document(
            id=doc_id,
            kb_id=kb.id,
            title=doc_id,
            filename=f"{doc_id}.txt",
            mime="text/plain",
            sha256=doc_id,
            size=1,
            status="indexed",
        )
    )
    await db.flush()


async def _group(
    db, creator: User, department_id: str | None, name: str, doc: str | None = None
) -> KnowledgeBase:
    kb = await _kb(db, creator, name, doc)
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


async def _agent(db, owner: User, own_doc: str | None = None) -> str:
    pid = f"p{_next()}"
    db.add(Project(id=pid, owner_id=owner.id, title="Bot", prompt="p"))
    await db.flush()
    if own_doc:
        kb = KnowledgeBase(
            id=f"kb{_next()}", account_id=owner.id, name="Bot", level="agent", agent_id=pid
        )
        db.add(kb)
        await db.flush()
        await _doc(db, kb, own_doc)
    return pid


async def _connect(db, agent_id: str, kb: KnowledgeBase) -> None:
    db.add(AgentConnection(agent_id=agent_id, kb_id=kb.id, enabled=True))
    await db.flush()


async def _company(db):
    """Priya (admin) with Rahul in Sales and Sam in Ops."""
    priya = await _user(db, "priya@x.io")
    rahul = await _colleague(db, priya, "rahul@x.io")
    sam = await _colleague(db, priya, "sam@x.io")
    sales = await service.create_department(db, priya, "Sales")
    ops = await service.create_department(db, priya, "Ops")
    await service.set_department_members(db, priya, sales.id, [rahul.id])
    await service.set_department_members(db, priya, ops.id, [sam.id])
    return priya, rahul, sam, sales, ops


async def test_delegate_scope_has_readable_collections(db):
    priya, rahul, sam, sales, ops = await _company(db)
    other = await _user(db, "other@y.io")
    await _agent(db, rahul, own_doc="d_agent")
    await _kb(db, rahul, "Mine", "d_mine")
    await _group(db, priya, None, "Handbook", "d_company")
    await _group(db, rahul, sales.id, "Pitches", "d_sales")
    await _group(db, sam, ops.id, "Runbooks", "d_ops")
    shared = await _kb(db, priya, "Policies", "d_shared")
    await _wiki_share(db, priya, shared, "organisation", await _org(db, priya))
    await _kb(db, priya, "Private", "d_private")
    await _kb(db, other, "Elsewhere", "d_other")
    await _group(db, other, None, "Their handbook", "d_other_company")

    scope = await scope_for_owner(db, rahul.id)
    assert scope.document_ids == {"d_agent", "d_mine", "d_company", "d_sales", "d_shared"}
    assert (await scope_for_owner(db, sam.id)).document_ids == {"d_company", "d_ops", "d_shared"}


async def test_agent_scope_only_connected_and_owner_readable(db):
    priya, rahul, sam, sales, ops = await _company(db)
    other = await _user(db, "other@y.io")
    agent = await _agent(db, rahul, own_doc="d_agent")
    pitches = await _group(db, priya, sales.id, "Pitches", "d_sales")
    runbooks = await _group(db, sam, ops.id, "Runbooks", "d_ops")
    elsewhere = await _kb(db, other, "Elsewhere", "d_other")
    await _group(db, priya, None, "Handbook", "d_company")  # readable, not connected
    for kb in (pitches, runbooks, elsewhere):
        await _connect(db, agent, kb)
    assert (await scope_for_agent(db, agent)).document_ids == {"d_agent", "d_sales"}

    # Rahul leaves Sales: the connection stays but adds nothing.
    await db.execute(
        delete(DepartmentMember).where(
            DepartmentMember.department_id == sales.id, DepartmentMember.user_id == rahul.id
        )
    )
    assert (await scope_for_agent(db, agent)).document_ids == {"d_agent"}


async def test_leaving_department_drops_scope_at_once(db):
    priya, rahul, _sam, sales, _ops = await _company(db)
    await _group(db, priya, sales.id, "Pitches", "d_sales")
    before = await scope_for_owner(db, rahul.id)
    assert "d_sales" in before.document_ids
    await db.execute(
        delete(DepartmentMember).where(
            DepartmentMember.department_id == sales.id, DepartmentMember.user_id == rahul.id
        )
    )
    after = await scope_for_owner(db, rahul.id)
    assert "d_sales" not in after.document_ids
    assert after.version != before.version


async def test_withdrawn_share_drops_scope_at_once(db):
    priya, rahul, sam, sales, _ops = await _company(db)
    kb = await _kb(db, priya, "Policies", "d_shared")
    await _wiki_share(db, priya, kb, "department", sales.id)
    before = await scope_for_owner(db, rahul.id)
    assert "d_shared" in before.document_ids
    assert "d_shared" not in (await scope_for_owner(db, sam.id)).document_ids
    await db.execute(delete(Share).where(Share.kind == "wiki", Share.thing_id == kb.id))
    after = await scope_for_owner(db, rahul.id)
    assert "d_shared" not in after.document_ids
    assert after.version != before.version


def _chunk(cid: str, kb: KnowledgeBase, doc_id: str) -> Chunk:
    return Chunk(id=cid, document_id=doc_id, kb_id=kb.id, ordinal=0, text=cid, unit_kind="section")


def _entity(eid: str, account: str, name: str) -> Entity:
    return Entity(id=eid, account_id=account, type="Organisation", name=name, norm_name=name)


async def test_graph_view_per_reader(db):
    priya, rahul, sam, sales, _ops = await _company(db)
    await service.set_department_members(db, priya, sales.id, [rahul.id, priya.id])
    company = await _group(db, priya, None, "Handbook", "doc_a")
    pitches = await _group(db, priya, sales.id, "Pitches", "doc_b")
    acct = priya.id
    db.add_all([_chunk("c_a", company, "doc_a"), _chunk("c_b", pitches, "doc_b")])
    db.add_all(
        [_entity("e1", acct, "Acme"), _entity("e2", acct, "Secret"), _entity("e3", acct, "Bolt")]
    )
    await db.flush()
    db.add_all(
        [
            Mention(
                id="m1", account_id=acct, entity_id="e1", chunk_id="c_a", document_id="doc_a",
                name="Acme",
            ),
            Mention(
                id="m2", account_id=acct, entity_id="e3", chunk_id="c_a", document_id="doc_a",
                name="Bolt",
            ),
            Mention(
                id="m3", account_id=acct, entity_id="e1", chunk_id="c_b", document_id="doc_b",
                name="Acme Internal",
            ),
            Mention(
                id="m4", account_id=acct, entity_id="e2", chunk_id="c_b", document_id="doc_b",
                name="Secret",
            ),
            Fact(id="F", account_id=acct, relation="supplies", source_id="e1", target_id="e3"),
            Fact(id="G", account_id=acct, relation="acquires", source_id="e1", target_id="e2"),
        ]
    )  # fmt: skip
    await db.flush()
    db.add_all(
        [
            FactSource(fact_id="F", chunk_id="c_a", document_id="doc_a"),
            FactSource(fact_id="F", chunk_id="c_b", document_id="doc_b"),
            FactSource(fact_id="G", chunk_id="c_b", document_id="doc_b"),
        ]
    )
    await db.flush()
    view.invalidate(acct)

    outside = await scope_for_owner(db, sam.id)
    assert outside.document_ids == {"doc_a"}
    facts = await view.facts_in_scope(db, acct, outside)
    assert [f.id for f in facts] == ["F"]
    assert {c.document_id for c in facts[0].citations} == {"doc_a"}
    assert await view.visible_entities(db, acct, outside) == {"e1": "Acme", "e3": "Bolt"}

    member = await scope_for_owner(db, rahul.id)
    assert member.document_ids == {"doc_a", "doc_b"}
    facts = {f.id: f for f in await view.facts_in_scope(db, acct, member)}
    assert set(facts) == {"F", "G"}
    assert {c.document_id for c in facts["F"].citations} == {"doc_a", "doc_b"}
    assert set(await view.visible_entities(db, acct, member)) == {"e1", "e2", "e3"}


async def test_mixed_account_scope_uses_text(db, app, monkeypatch):
    priya, rahul, _sam, _sales, _ops = await _company(db)
    await _kb(db, rahul, "Mine", "d_mine")
    await _group(db, priya, None, "Handbook", "d_company")
    monkeypatch.setenv("ZEROLAG_KNOWLEDGE_RETRIEVAL_MODE", "graph")

    class Reranker:
        async def rerank(self, query, cands, top):
            return []

    async def fake_models(_app):
        return object(), Reranker()

    graph_calls, hybrid_calls = [], []

    async def fake_context(db_, scope, query, **kw):
        graph_calls.append(kw["account_id"])
        return SimpleNamespace(context=SimpleNamespace(passages=[]), best_score=None)

    async def fake_hybrid(db_, scope, query, **kw):
        hybrid_calls.append(scope.document_ids)
        return []

    monkeypatch.setattr(retrieval.jobs, "models", fake_models)
    monkeypatch.setattr(retrieval, "retrieve_context", fake_context)
    monkeypatch.setattr(retrieval, "hybrid", fake_hybrid)

    mixed = await scope_for_owner(db, rahul.id)
    assert mixed.document_ids == {"d_mine", "d_company"}
    _, refused = await retrieval.retrieve_passages(db, app, mixed, "q")
    assert refused and graph_calls == [] and hybrid_calls == [{"d_mine", "d_company"}]

    _, refused = await retrieval.retrieve_passages(db, app, Scope.of(["d_company"]), "q")
    assert refused and graph_calls == [priya.id] and len(hybrid_calls) == 1


async def _connected(db, agent_id: str) -> set[str]:
    return set(
        await db.scalars(select(AgentConnection.kb_id).where(AgentConnection.agent_id == agent_id))
    )


async def test_attach_prefers_own_by_name(db):
    priya, rahul, _sam, _sales, _ops = await _company(db)
    mine = await _kb(db, rahul, "Policies")
    await _group(db, priya, None, "policies")
    builder_agent = await _agent(db, rahul)
    assert await kplan.connect_plan(db, rahul.id, builder_agent, False, ["Policies"]) == []
    assert await _connected(db, builder_agent) == {mine.id}
    employee_agent = await _agent(db, rahul)
    await attach_knowledge(db, rahul.id, employee_agent, ["POLICIES"])
    assert await _connected(db, employee_agent) == {mine.id}


async def test_attach_finds_company_collection(db):
    priya, rahul, _sam, _sales, _ops = await _company(db)
    handbook = await _group(db, priya, None, "Handbook")
    agent = await _agent(db, rahul)
    assert await kplan.missing_names(db, rahul.id, ["Handbook"]) == []
    assert await kplan.connect_plan(db, rahul.id, agent, False, ["Handbook"]) == []
    assert await _connected(db, agent) == {handbook.id}
    listed = await kplan.list_for_builder(db, rahul.id, agent)
    assert listed["company_knowledge"] == [
        {"name": "Handbook", "ready_documents": 0, "level": "company"}
    ]
    employee_agent = await _agent(db, rahul)
    await attach_knowledge(db, rahul.id, employee_agent, ["Handbook"])
    assert await _connected(db, employee_agent) == {handbook.id}


async def test_attachable_order(db):
    priya, rahul, sam, sales, ops = await _company(db)
    await service.set_department_members(db, priya, ops.id, [sam.id, rahul.id])
    shared = await _kb(db, priya, "A shared")
    await _wiki_share(db, priya, shared, "organisation", await _org(db, priya))
    ops_kb = await _group(db, priya, ops.id, "Z ops")
    sales_kb = await _group(db, priya, sales.id, "A sales")
    company = await _group(db, priya, None, "Y company")
    mine = await _kb(db, rahul, "X mine")
    got = await kplan.attachable_bases(db, rahul.id)
    assert [(kb.id, origin) for kb, origin in got] == [
        (mine.id, "yours"),
        (company.id, "company"),
        (ops_kb.id, "department:Ops"),
        (sales_kb.id, "department:Sales"),
        (shared.id, "shared"),
    ]


async def test_attach_knowledge_creates_personal_when_none(db):
    _priya, rahul, _sam, _sales, _ops = await _company(db)
    agent = await _agent(db, rahul)
    await attach_knowledge(db, rahul.id, agent, ["Brand new"])
    (kb_id,) = await _connected(db, agent)
    kb = await db.get(KnowledgeBase, kb_id)
    assert (kb.account_id, kb.level, kb.name) == (rahul.id, "company", "Brand new")
    assert await db.get(KbGroup, kb_id) is None


async def test_attach_knowledge_matches_names_like_connect_plan(db):
    """Names match as `connect_plan` matches them (NFKC, case and outer spaces ignored), so a
    plan naming "  ＰＯＬＩＣＩＥＳ " connects the existing collection, not a new one."""
    _priya, rahul, _sam, _sales, _ops = await _company(db)
    mine = await _kb(db, rahul, "Policies ")
    agent = await _agent(db, rahul)
    await attach_knowledge(
        db, rahul.id, agent, ["  \uff30\uff2f\uff2c\uff29\uff23\uff29\uff25\uff33 "]
    )
    assert await _connected(db, agent) == {mine.id}
    again = await _agent(db, rahul)
    await attach_knowledge(db, rahul.id, again, ["Brand new", " brand NEW"])
    (kb_id,) = await _connected(db, again)  # one new collection, not two
    assert (await db.get(KnowledgeBase, kb_id)).name == "Brand new"


async def test_delete_kb_removes_group_editors_and_shares(db):
    from zerolag.knowledge.scope import delete_kb

    priya, rahul, _sam, sales, _ops = await _company(db)
    group = await _group(db, priya, sales.id, "Pitches", "d_sales")
    personal = await _kb(db, priya, "Policies", "d_shared")
    await _wiki_share(db, priya, personal, "department", sales.id)
    db.add(KbEditor(kb_id=personal.id, user_id=rahul.id, added_by=priya.id))
    await db.flush()
    await delete_kb(db, group)
    await delete_kb(db, personal)
    assert await db.scalar(select(KbGroup.kb_id)) is None
    assert await db.scalar(select(KbEditor.kb_id)) is None
    assert await db.scalar(select(Share.id).where(Share.kind == "wiki")) is None
    assert (await scope_for_owner(db, rahul.id)).document_ids == frozenset()
