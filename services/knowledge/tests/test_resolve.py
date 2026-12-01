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
    # two "Neha Fernandes" nodes that never shared context (people never merge on a unique
    # name alone)
    for org in ("Corvane Urban Homes", "Corvane Coastal Realty"):
        _, (c,) = await make_doc(s, name=org)
        await put(s, c, ex([m("Person", "Neha Fernandes"), m("Organisation", org)]))
    assert len(await entities(s, "Person")) == 2
    # a third mention co-mentioned with both developers matches both equally
    _, (c,) = await make_doc(s, name="press")
    await put(
        s,
        c,
        ex(
            [
                m("Person", "Neha Fernandes"),
                m("Organisation", "Corvane Urban Homes"),
                m("Organisation", "Corvane Coastal Realty"),
            ]
        ),
    )
    assert len(await entities(s, "Person")) == 3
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
        "corvane holdings": 0,
        "skyline heights pune": 1,
        "skyline heights mumbai": 1,
        "orchid square bengaluru 2 bhk": 3,
        "orchid square bengaluru 3 bhk": 3,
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
    await put(s, b, ex([m("Organisation", "Corvane Holdings")]), embedder=emb)  # no context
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


async def test_sibling_unit_types_never_merge(gsession):
    """The live run merged every unit type of a project: fuzzy ~96 plus the shared parent."""
    s = gsession
    _, (c,) = await make_doc(s, name="brochure", chunks=1)
    sizes = ["1 BHK", "1 BHK Compact", "2 BHK", "2 BHK Large", "2.5 BHK", "3 BHK", "Penthouse"]
    await put(
        s,
        c,
        ex(
            [m("Project", "Orchid Square Bengaluru")]
            + [
                m("UnitType", f"Orchid Square Bengaluru · {u}", parent="Orchid Square Bengaluru")
                for u in sizes
            ]
        ),
    )
    _, (c2,) = await make_doc(s, name="price list")
    await put(
        s,
        c2,
        ex([m("UnitType", "Orchid Square Bengaluru · 3 BHK", parent="Orchid Square Bengaluru")]),
    )
    units = await entities(s, "UnitType")
    assert sorted(u.name.split(" · ")[1] for u in units) == sorted(sizes)
    assert all(u.aliases == [] for u in units)
    assert any(r.rule == "exact" for r in await log(s) if r.mention.endswith("· 3 BHK"))


class FixedCosine:
    """Two names at a chosen cosine, everything else orthogonal."""

    def __init__(self, a: str, b: str, cos: float):
        self.a, self.b, self.cos = normalise(a), normalise(b), cos

    def embed_docs(self, texts):
        out = []
        for t in texts:
            v = [0.0] * 768
            n = normalise(t)
            if n == self.a:
                v[0] = 1.0
            elif n == self.b:
                v[0], v[1] = self.cos, (1 - self.cos**2) ** 0.5
            else:
                v[5 + len(n) % 700] = 1.0
            out.append(v)
        return out


async def test_pune_and_mumbai_never_merge_even_at_high_cosine(gsession):
    s = gsession
    emb = FixedCosine("Skyline Heights Pune", "Skyline Heights Mumbai", 0.95)
    # the places are known to the account (Place entities), and both names share a document
    _, (c1, c2) = await make_doc(s, name="price list", chunks=2)
    await put(
        s,
        c1,
        ex([m("Place", "Pune"), m("Place", "Mumbai"), m("Project", "Skyline Heights Pune")]),
        embedder=emb,
    )
    await put(s, c2, ex([m("Project", "Skyline Heights Mumbai")]), embedder=emb)
    assert len(await entities(s, "Project")) == 2
    assert not any(r.rule == "embedding" for r in await log(s))


async def test_embedding_still_merges_names_without_distinguishing_tokens(gsession):
    s = gsession
    emb = FixedCosine("Corvane Developers", "Corvane Group", 0.95)
    _, (c1, c2) = await make_doc(s, name="profile", chunks=2)
    await put(s, c1, ex([m("Organisation", "Corvane Developers")]), embedder=emb)
    await put(s, c2, ex([m("Organisation", "Corvane Group")]), embedder=emb)
    assert len(await entities(s, "Organisation")) == 1


async def test_three_exact_mentions_in_different_documents_are_one_entity(gsession):
    """The live run split this company three ways: no shared context between the documents."""
    s = gsession
    for name, other in (
        ("orchid brochure", "Orchid Square Bengaluru"),
        ("kochi brochure", "Palm Grove Kochi"),
        ("company profile", "Vikram Nair"),
    ):
        _, (c,) = await make_doc(s, name=name)
        kind = "Person" if other == "Vikram Nair" else "Project"
        await put(s, c, ex([m("Organisation", "Corvane Southern Estates Pvt Ltd"), m(kind, other)]))
    (org,) = await entities(s, "Organisation")
    assert len(await mentions_of(s, org.id)) == 3
    signals = [r.signal for r in await log(s) if r.mention.startswith("Corvane Southern")]
    assert signals.count("unique_name") == 2


async def test_unique_name_needs_two_words_and_no_person(gsession):
    s = gsession
    for name in ("one", "two"):
        _, (c,) = await make_doc(s, name=name)
        # no context: each name alone in its own document
        await put(s, c, ex([m("Organisation", "Corvane")]))
        _, (c,) = await make_doc(s, name=f"{name} people")
        await put(s, c, ex([m("Person", "Vikram Nair")]))
    assert len(await entities(s, "Organisation")) == 2
    assert len(await entities(s, "Person")) == 2


async def test_name_containing_the_place_matches_a_place_qualifier(gsession):
    """ "Orchid Square Bengaluru" with and without place=Bengaluru is one project, not a
    one-sided qualifier that splits it."""
    s = gsession
    _, (c,) = await make_doc(s, name="brochure")
    await put(s, c, ex([m("Project", "Orchid Square Bengaluru", place="Bengaluru")]))
    _, (c,) = await make_doc(s, name="directory")
    await put(s, c, ex([m("Project", "Orchid Square Bengaluru")]))
    assert len(await entities(s, "Project")) == 1


async def test_a_finer_place_is_the_same_place(gsession):
    """ "Assagao, Goa" and "Goa" are one place at two granularities, not a conflict."""
    s = gsession
    _, (c1, c2) = await make_doc(s, name="brochure", chunks=2)
    await put(s, c1, ex([m("Project", "Palm Grove Goa", place="Assagao, Goa")]))
    await put(s, c2, ex([m("Project", "Palm Grove Goa", place="Goa")]))
    _, (c3,) = await make_doc(s, name="kochi")
    await put(s, c3, ex([m("Project", "Palm Grove Kochi", place="Kochi")]))
    assert sorted(e.name for e in await entities(s, "Project")) == [
        "Palm Grove Goa",
        "Palm Grove Kochi",
    ]


async def test_a_tie_between_duplicates_of_one_name_joins_the_largest(gsession):
    """Duplicates split by an earlier decision must not breed a third copy on every tie."""
    from zerolag_knowledge.models import Entity as E

    s = gsession
    _, (c1, c2, c3) = await make_doc(s, name="price list", chunks=3)
    # two existing nodes of the same name and place (made directly: the rules would not split
    # them any more), one with two mentions
    for c, n in ((c1, "x" * 32), (c2, "y" * 32)):
        s.add(
            E(
                id=n,
                account_id="a1",
                type="Project",
                name="Palm Grove Goa",
                norm_name="palm grove goa",
                aliases=[],
                place="goa",
            )
        )
        await s.flush()
        s.add(
            Mention(
                id=n,
                account_id="a1",
                entity_id=n,
                chunk_id=c.id,
                document_id=c.document_id,
                name="Palm Grove Goa",
                span="",
                qualifier={},
            )
        )
    s.add(
        Mention(
            id="z" * 32,
            account_id="a1",
            entity_id="y" * 32,
            chunk_id=c1.id,
            document_id=c1.document_id,
            name="Palm Grove Goa",
            span="",
            qualifier={},
        )
    )
    await s.commit()
    await put(s, c3, ex([m("Project", "Palm Grove Goa", place="Goa")]))
    assert len(await entities(s, "Project")) == 2
    (row,) = [r for r in await log(s)]
    assert row.entity_id == "y" * 32 and row.signal.endswith("+duplicate")


def test_distinguishing_tokens():
    from zerolag_knowledge.graph.resolve import distinguishing

    places = frozenset({"pune", "mumbai"})
    n = normalise
    assert distinguishing(n("Orchid · 2 BHK"), n("Orchid · 3 BHK"), places) == "number_differs"
    assert distinguishing(n("Tower 1"), n("Tower 2"), places) == "number_differs"
    assert (
        distinguishing(n("Skyline Heights Pune"), n("Skyline Heights Mumbai"), places)
        == "place_token_differs"
    )
    assert (
        distinguishing(
            n("Orchid · 3 BHK Large"),
            n("Orchid · 3 BHK Premium"),
            places,
            raw_a="Orchid · 3 BHK Large",
            raw_b="Orchid · 3 BHK Premium",
        )
        == "leaf_differs"
    )
    # the leaf also comes from the parent when an alias has lost its "·"
    assert (
        distinguishing(
            "orchid 3 bhk large",
            "orchid 3 bhk premium",
            places,
            parent_a="orchid",
            parent_b="orchid",
        )
        == "leaf_differs"
    )
    assert distinguishing(n("Corvane Developers"), n("Corvane Group"), places) is None


async def test_embedding_never_merges_siblings_that_differ_in_the_leaf(gsession):
    s = gsession
    a, b = "Orchid Square Bengaluru · 3 BHK Large", "Orchid Square Bengaluru · 3 BHK Premium"
    emb = FixedCosine(a, b, 0.97)
    _, (c1, c2) = await make_doc(s, name="brochure", chunks=2)
    await put(s, c1, ex([m("UnitType", a, parent="Orchid Square Bengaluru")]), embedder=emb)
    await put(s, c2, ex([m("UnitType", b, parent="Orchid Square Bengaluru")]), embedder=emb)
    assert len(await entities(s, "UnitType")) == 2


async def test_embedding_never_merges_names_that_differ_in_a_number(gsession):
    s = gsession
    emb = FixedCosine("Corvane Tower 1", "Corvane Tower 2", 0.97)
    _, (c1, c2) = await make_doc(s, name="brochure", chunks=2)
    await put(s, c1, ex([m("Tower", "Corvane Tower 1")]), embedder=emb)
    await put(s, c2, ex([m("Tower", "Corvane Tower 2")]), embedder=emb)
    assert len(await entities(s, "Tower")) == 2
