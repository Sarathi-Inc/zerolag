from graph_helpers import (
    corpus_ontology,
    ex,
    f,
    m,
    make_doc,
)
from sqlalchemy import select

from zerolag_knowledge.graph import (
    attr_values_in_scope,
    delete_document,
    facts_in_scope,
    invalidate,
    store_extraction,
    visible_entities,
    visible_facts,
)
from zerolag_knowledge.graph import view as view_module
from zerolag_knowledge.models import Entity, Fact
from zerolag_knowledge.scope import Scope


async def put(session, chunk, extraction, account="a1"):
    await store_extraction(session, account, chunk, extraction, ontology=corpus_ontology())
    await session.commit()


async def two_documents(s):
    """A and B both say Skyline Heights Pune is developed by Corvane Urban Homes; only B names
    the jogging track and the tower count of 5; B spells the developer differently."""
    a, (ca,) = await make_doc(s, name="a")
    b, (cb,) = await make_doc(s, "kb2", name="b")
    await put(
        s,
        ca,
        ex(
            [
                m("Project", "Skyline Heights Pune", {"tower_count": "4"}, place="Pune"),
                m("Organisation", "Corvane Urban Homes"),
            ],
            [f("developed_by", "Skyline Heights Pune", "Corvane Urban Homes")],
        ),
    )
    await put(
        s,
        cb,
        ex(
            [
                m("Project", "Skyline Heights Pune", {"tower_count": "5"}, place="Pune"),
                m("Organisation", "Corvane Urban Homes Pvt Ltd"),
                m("Amenity", "Rooftop jogging track"),
            ],
            [
                f("developed_by", "Skyline Heights Pune", "Corvane Urban Homes Pvt Ltd"),
                f("has_amenity", "Skyline Heights Pune", "Rooftop jogging track"),
            ],
        ),
    )
    facts = {x.relation: x.id for x in await s.scalars(select(Fact))}
    ents = {x.type: x.id for x in await s.scalars(select(Entity))}
    return a, b, ca, cb, facts, ents


async def test_scope_without_b_leaves_no_trace_of_b(gsession):
    s = gsession
    a, b, ca, _, facts, ents = await two_documents(s)
    only_a = Scope.of([a.id])

    # B-only facts are invisible; the shared fact stays
    assert await visible_facts(s, "a1", only_a) == {facts["developed_by"]}
    # the shared fact cites only A
    (vf,) = await facts_in_scope(s, "a1", only_a)
    assert vf.id == facts["developed_by"]
    assert [(c.chunk_id, c.document_id) for c in vf.citations] == [(ca.id, a.id)]
    # B's attribute values are hidden
    values = await attr_values_in_scope(s, "a1", [ents["Project"]], only_a)
    assert [(v.name, v.value, v.document_id) for v in values] == [("tower_count", "4", a.id)]
    # B-only entities are invisible; shared ones are named from A's mentions only
    seen = await visible_entities(s, "a1", only_a)
    assert ents["Amenity"] not in seen
    assert seen[ents["Organisation"]] == "Corvane Urban Homes"

    both = Scope.of([a.id, b.id])
    assert await visible_facts(s, "a1", both) == set(facts.values())
    (shared,) = await facts_in_scope(s, "a1", both, [facts["developed_by"]])
    assert {c.document_id for c in shared.citations} == {a.id, b.id}
    assert len(await attr_values_in_scope(s, "a1", [ents["Project"]], both)) == 2


async def test_empty_scope_sees_nothing(gsession):
    s = gsession
    await two_documents(s)
    empty = Scope.of([])
    assert await visible_facts(s, "a1", empty) == set()
    assert await facts_in_scope(s, "a1", empty) == []
    assert await visible_entities(s, "a1", empty) == {}


async def test_visible_facts_follow_a_checklist_change(gsession):
    s = gsession
    a, b, _, _, facts, _ = await two_documents(s)
    first = Scope.of([a.id, b.id])
    assert await visible_facts(s, "a1", first) == set(facts.values())
    # the agent switches B off: a new scope version, so a new set, with no graph change
    switched = Scope.of([a.id])
    assert switched.version != first.version
    assert await visible_facts(s, "a1", switched) == {facts["developed_by"]}
    # and back on
    assert await visible_facts(s, "a1", Scope.of([b.id, a.id])) == set(facts.values())


async def test_cache_is_keyed_and_invalidated_by_document_changes(gsession):
    s = gsession
    a, b, ca, _, facts, _ = await two_documents(s)
    scope = Scope.of([a.id, b.id])
    before = await visible_facts(s, "a1", scope)
    assert await visible_facts(s, "a1", scope) is before  # served from the cache

    # a new fact from A: the store does not invalidate, the ingest does after commit
    await put(
        s,
        ca,
        ex(
            [m("Project", "Skyline Heights Pune", place="Pune"), m("Amenity", "Clubhouse")],
            [f("has_amenity", "Skyline Heights Pune", "Clubhouse")],
        ),
    )
    invalidate("a1")
    after = await visible_facts(s, "a1", scope)
    assert len(after) == len(before) + 1

    # deleting B invalidates by itself
    await delete_document(s, b.id)
    left = await visible_facts(s, "a1", scope)
    assert facts["has_amenity"] not in left and facts["developed_by"] in left


async def test_a_change_in_another_account_keeps_this_cache(gsession):
    s = gsession
    a, b, *_ = await two_documents(s)
    scope = Scope.of([a.id, b.id])
    before = await visible_facts(s, "a1", scope)
    invalidate("a2")
    assert await visible_facts(s, "a1", scope) is before
    assert view_module.generation("a1") >= 0


async def test_scope_never_reaches_another_account(gsession):
    s = gsession
    _, (cx,) = await make_doc(s, "kbx", name="x")
    await put(
        s,
        cx,
        ex(
            [m("Project", "Orchid Square"), m("Organisation", "Corvane Southern Estates")],
            [f("developed_by", "Orchid Square", "Corvane Southern Estates")],
        ),
        account="a2",
    )
    # even a scope that names a2's document shows a1 nothing from it
    scope = Scope.of([cx.document_id])
    assert await visible_facts(s, "a1", scope) == set()
    assert await visible_entities(s, "a1", scope) == {}
    assert len(await visible_facts(s, "a2", scope)) == 1
