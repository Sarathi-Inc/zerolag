from typing import ClassVar

from graph_helpers import (
    corpus_ontology,
    entities,
    ex,
    f,
    m,
    make_doc,
    world,
)
from sqlalchemy import select

from zerolag_knowledge.graph import normalise, store_extraction
from zerolag_knowledge.graph.resolve import EMBED_MIN, MentionIn, resolve
from zerolag_knowledge.models import Fact, Mention, MergeLog


async def put(session, chunk, extraction, **kw):
    await store_extraction(session, "a1", chunk, extraction, **kw)
    await session.commit()


async def mentions_of(session, entity_id):
    return list(await session.scalars(select(Mention).where(Mention.entity_id == entity_id)))


async def log(session):
    return list(await session.scalars(select(MergeLog)))


def test_normalise():
    assert normalise("Skyline Heights Pune · 2 BHK") == "skyline heights pune 2 bhk"
    assert normalise("Corvane Urban Homes Pvt. Ltd.") == "corvane urban homes"
    assert normalise("  HORIZON   developers ") == "horizon developers"


async def test_same_entity_from_two_documents_is_merged_with_two_mentions(gsession):
    s = gsession
    _, (a,) = await make_doc(s, name="brochure")
    _, (b,) = await make_doc(s, "kb2", name="price list")
    for c in (a, b):
        await put(
            s,
            c,
            ex(
                [m("Project", "Skyline Heights Pune"), m("Organisation", "Corvane Developers")],
                [f("developed_by", "Skyline Heights Pune", "Corvane Developers")],
            ),
        )
    (proj,) = await entities(s, "Project")
    (org,) = await entities(s, "Organisation")
    assert {x.document_id for x in await mentions_of(s, proj.id)} == {a.document_id, b.document_id}
    assert len(await mentions_of(s, org.id)) == 2
    rules = {(r.mention, r.rule, r.signal) for r in await log(s) if r.document_id == b.document_id}
    assert ("Skyline Heights Pune", "exact", "co_mention") in rules
    assert len(list(await s.scalars(select(Fact)))) == 1


async def test_corpus_near_name_pairs_stay_apart(gsession):
    s = gsession
    w = world()["projects"]
    pairs = [(w["skyline_pune"], w["skyline_mumbai"]), (w["palm_goa"], w["palm_kochi"])]
    for one, two in pairs:
        assert one["name"] == two["name"] and one["city"] != two["city"]  # the corpus trap
        for p in (one, two):
            _, (c,) = await make_doc(s, name=f"brochure {p['name']} {p['city']}")
            # the extractor qualifies projects with their city; the developer is co-mentioned
            await put(
                s,
                c,
                ex(
                    [
                        m("Project", f"{p['name']} {p['city']}", place=p["city"]),
                        m("Organisation", "Corvane Developers", {"headquarters": "Pune"}),
                        m(
                            "UnitType",
                            f"{p['name']} {p['city']} · 2 BHK",
                            parent=f"{p['name']} {p['city']}",
                        ),
                    ]
                ),
            )
    projects = await entities(s, "Project")
    assert sorted(e.name for e in projects) == [
        "Palm Grove Goa",
        "Palm Grove Kochi",
        "Skyline Heights Mumbai",
        "Skyline Heights Pune",
    ]
    assert len(await entities(s, "UnitType")) == 4
    # the developer itself does merge (shared attribute)
    assert len(await entities(s, "Organisation")) == 1
    # each unit type is part of its own project
    by_id = {e.id: e.name for e in projects}
    for u in await entities(s, "UnitType"):
        (link,) = await s.scalars(
            select(Fact).where(Fact.source_id == u.id, Fact.relation == "part_of")
        )
        assert u.name.startswith(by_id[link.target_id])


async def test_equal_names_with_differing_places_are_blocked(gsession):
    s = gsession
    for city in ("Pune", "Mumbai"):
        _, (c,) = await make_doc(s, name=city)
        await put(
            s,
            c,
            ex(
                [
                    m("Project", "Skyline Heights", place=city),
                    m("Organisation", "Corvane Developers"),
                ]
            ),
        )
    assert len(await entities(s, "Project")) == 2
    blocked = [r for r in await log(s) if r.rule == "new_blocked"]
    assert blocked and blocked[0].signal == "place_differs"


async def test_unqualified_name_does_not_join_a_qualified_project(gsession):
    """token_set_ratio scores a word subset at 100: without the subset guard, a press release's
    bare "Skyline Heights" (which may be the Mumbai one) would join the Pune project."""
    s = gsession
    _, (c,) = await make_doc(s, name="Pune")
    await put(
        s, c, ex([m("Project", "Skyline Heights Pune"), m("Organisation", "Corvane Developers")])
    )
    _, (c,) = await make_doc(s, name="press")
    await put(s, c, ex([m("Project", "Skyline Heights"), m("Organisation", "Corvane Developers")]))
    assert len(await entities(s, "Project")) == 2


async def test_two_equally_good_candidates_merge_with_neither(gsession):
    s = gsession
    # two bare "Skyline Heights" nodes that never shared context
    for org in ("Corvane Urban Homes", "Corvane Coastal Realty"):
        _, (c,) = await make_doc(s, name=org)
        await put(s, c, ex([m("Project", "Skyline Heights"), m("Organisation", org)]))
    assert len(await entities(s, "Project")) == 2
    # a third mention co-mentioned with both developers matches both equally
    _, (c,) = await make_doc(s, name="press")
    await put(
        s,
        c,
        ex(
            [
                m("Project", "Skyline Heights"),
                m("Organisation", "Corvane Urban Homes"),
                m("Organisation", "Corvane Coastal Realty"),
            ]
        ),
    )
    assert len(await entities(s, "Project")) == 3
    assert any(r.rule == "new_ambiguous" for r in await log(s))


async def test_equal_names_without_any_shared_context_stay_apart(gsession):
    s = gsession
    for name in ("one", "two"):
        _, (c,) = await make_doc(s, name=name)
        await put(s, c, ex([m("Person", "Neha Fernandes")]))
    assert len(await entities(s, "Person")) == 2
    assert any(r.rule == "new_blocked" and r.signal == "no_context" for r in await log(s))


async def test_same_document_is_a_context_signal(gsession):
    s = gsession
    _, (c1, c2) = await make_doc(s, name="profile", chunks=2)
    await put(s, c1, ex([m("Person", "Neha Fernandes")]))
    await put(s, c2, ex([m("Person", "Neha Fernandes")]))
    assert len(await entities(s, "Person")) == 1


async def test_fuzzy_name_with_shared_attribute_merges_and_records_the_alias(gsession):
    s = gsession
    _, (a,) = await make_doc(s, name="one")
    _, (b,) = await make_doc(s, name="two")
    await put(s, a, ex([m("Organisation", "Corvane Urban Homes", {"city": "Pune"})]))
    await put(s, b, ex([m("Organisation", "Corvane Urban Home", {"city": "pune"})]))
    (org,) = await entities(s, "Organisation")
    assert org.aliases == ["corvane urban home"]
    (row,) = [r for r in await log(s) if r.document_id == b.document_id]
    assert (row.rule, row.signal) == ("fuzzy", "attribute") and row.score >= 92


async def test_values_are_never_merged(gsession):
    s = gsession
    for name in ("one", "two"):
        _, (c,) = await make_doc(s, name=name)
        await put(
            s,
            c,
            ex(
                [
                    m("UnitType", "Skyline Heights Pune · 2 BHK", parent="Skyline Heights Pune"),
                    m("Amount", "86 lakh"),
                ],
                [f("has_base_price", "Skyline Heights Pune · 2 BHK", "86 lakh")],
            ),
            ontology=corpus_ontology(),
        )
    assert len(await entities(s, "Amount")) == 2
    assert len(await entities(s, "UnitType")) == 1
    assert len(list(await s.scalars(select(Fact)))) == 2  # each keeps its own provenance


async def test_type_aliases_resolve_to_the_canonical_type(gsession):
    s = gsession
    _, (a,) = await make_doc(s, name="one")
    await put(s, a, ex([m("Organisation", "Corvane Developers"), m("Person", "Arjun Bhatt")]))
    _, (b,) = await make_doc(s, name="two")
    await put(
        s,
        b,
        ex([m("Developer", "Corvane Developers"), m("Person", "Arjun Bhatt")]),
        ontology=corpus_ontology(),
    )
    assert len(await entities(s, "Organisation")) == 1
    assert await entities(s, "Developer") == []


class StubEmbedder:
    """Names in the same group get the same vector; others are orthogonal."""

    groups: ClassVar[dict[str, int]] = {
        "corvane group": 0,
        "corvane developers": 0,
        "orchid square": 1,
    }

    def embed_docs(self, texts):
        out = []
        for t in texts:
            v = [0.0] * 768
            v[self.groups.get(normalise(t), 2 + len(t) % 700)] = 1.0
            out.append(v)
        return out


async def test_embedding_match_needs_context(gsession):
    s = gsession
    emb = StubEmbedder()
    _, (a, a2) = await make_doc(s, name="one", chunks=2)
    await put(s, a, ex([m("Organisation", "Corvane Developers")]), embedder=emb)
    await put(s, a2, ex([m("Organisation", "Corvane Group")]), embedder=emb)  # same document
    _, (b,) = await make_doc(s, name="two")
    await put(s, b, ex([m("Organisation", "Corvane Group")]), embedder=emb)  # no context
    orgs = await entities(s, "Organisation")
    assert len(orgs) == 2
    rules = [(r.rule, r.signal) for r in await log(s)]
    assert ("embedding", "same_document") in rules
    assert EMBED_MIN == 0.90


async def test_resolve_logs_every_decision(gsession):
    s = gsession
    _, (c,) = await make_doc(s, name="one")
    mi = MentionIn(type="Person", name="Vikram Nair", chunk_id=c.id, document_id=c.document_id)
    eid = await resolve(s, "a1", mi)
    (row,) = await log(s)
    assert (row.entity_id, row.mention_id, row.rule) == (eid, mi.id, "new")


async def test_accounts_never_share_entities(gsession):
    s = gsession
    _, (a,) = await make_doc(s, name="one")
    _, (x,) = await make_doc(s, "kbx", name="one")
    await put(s, a, ex([m("Organisation", "Corvane Developers", {"city": "Pune"})]))
    await store_extraction(
        s, "a2", x, ex([m("Organisation", "Corvane Developers", {"city": "Pune"})])
    )
    await s.commit()
    assert len(await entities(s, "Organisation")) == 2


async def test_one_sided_place_needs_a_strong_signal(gsession):
    """Pune's "Skyline Heights" is known; a bare "Skyline Heights" elsewhere, co-mentioned with
    the developer, may be the Mumbai project: a co-mention alone must not merge them."""
    s = gsession
    _, (c,) = await make_doc(s, name="pune brochure")
    await put(
        s,
        c,
        ex(
            [m("Project", "Skyline Heights", place="Pune"), m("Organisation", "Corvane Developers")]
        ),
    )
    _, (c,) = await make_doc(s, name="press")
    await put(s, c, ex([m("Project", "Skyline Heights"), m("Organisation", "Corvane Developers")]))
    assert len(await entities(s, "Project")) == 2
    assert any(r.signal == "one_sided_qualifier" for r in await log(s))


async def test_one_sided_place_merges_on_a_shared_attribute(gsession):
    s = gsession
    rera = {"rera_registration": "P52100048211"}
    _, (c,) = await make_doc(s, name="pune brochure")
    await put(s, c, ex([m("Project", "Skyline Heights", rera, place="Pune")]))
    _, (c,) = await make_doc(s, name="press")
    await put(s, c, ex([m("Project", "Skyline Heights", rera)]))
    assert len(await entities(s, "Project")) == 1


async def test_facts_resolve_alternate_spellings_of_a_mention(gsession):
    s = gsession
    _, (c,) = await make_doc(s, name="price list")
    await put(
        s,
        c,
        ex(
            [
                m("Project", "Skyline Heights Pune"),
                m("Organisation", "Corvane Urban Homes Pvt. Ltd."),
            ],
            [f("developed_by", "skyline heights pune", "Corvane Urban Homes Pvt Ltd")],
        ),
    )
    (fact,) = await s.scalars(select(Fact).where(Fact.relation == "developed_by"))
    assert fact.source_id and fact.target_id


async def test_concurrent_writers_in_one_account_make_one_entity(kdb, gsession):
    """The account advisory lock serialises resolve-then-create across sessions."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    s = gsession
    _, (ca,) = await make_doc(s, name="a")
    _, (cb,) = await make_doc(s, name="b")
    maker = async_sessionmaker(kdb, expire_on_commit=False)

    async def write(chunk):
        async with maker() as other:
            await store_extraction(
                other, "a1", chunk, ex([m("Project", "Skyline Heights Pune", place="Pune")])
            )
            await asyncio.sleep(0.05)  # widen the window between resolve and commit
            await other.commit()

    await asyncio.gather(write(ca), write(cb))
    (proj,) = await entities(s, "Project")
    assert len(await mentions_of(s, proj.id)) == 2
