from dataclasses import dataclass
from pathlib import Path

import pytest

from zerolag_ontology import (
    EntityType,
    Ontology,
    OntologyError,
    OntologyStore,
    base,
    coverage,
    draft,
    extend,
    load_owl,
    load_yaml,
)

FIXTURE = Path(__file__).parent / "fixtures" / "realestate.owl"


def test_base_loads():
    b = base()
    assert set(b.entity_types) == {
        "Document", "Section", "Person", "Organisation", "Place",
        "Date", "Amount", "Product", "Event",
    }  # fmt: skip
    assert len(b.version) == 16 and b.parent is None


def test_extend_adds_and_links_parent():
    b = base()
    e = extend(b, {"entity_types": {"Project": {"description": "A development."}}})
    assert "Project" in e.entity_types and e.parent == b.version and e.version != b.version


def test_extend_refuses_redefinition_but_allows_identical():
    b = base()
    with pytest.raises(OntologyError, match="can't be redefined"):
        extend(b, {"entity_types": {"Person": {"description": "Different."}}})
    same = {"entity_types": {"Person": b.entity_types["Person"].model_dump(exclude={"name"})}}
    assert extend(b, same).entity_types == b.entity_types


def test_yaml_round_trip_and_stable_version():
    e = extend(
        base(),
        {
            "entity_types": {"Project": {"examples": ["Palm Grove"]}},
            "relation_types": {"located_in": {"source": "Project", "target": "Place"}},
        },
    )
    again, report = load_yaml(e.to_yaml())
    assert report == []
    assert again.entity_types == e.entity_types and again.relation_types == e.relation_types
    assert again.version == e.version


def test_yaml_errors_are_plain():
    with pytest.raises(OntologyError, match="PascalCase"):
        load_yaml("entity_types:\n  bad_name: {}\n")
    with pytest.raises(OntologyError, match="not an entity type"):
        load_yaml("relation_types:\n  r: {source: A, target: B}\n")


def test_owl_import():
    ont, report = load_owl(FIXTURE.read_bytes())
    assert set(ont.entity_types) == {"Project", "Developer", "UnitType"}
    assert "A residential development." in ont.entity_types["Project"].description
    assert "http://example.org/realestate#Project" in ont.entity_types["Project"].description
    assert "unit_type" in ont.entity_types["UnitType"].aliases
    builds = ont.relation_types["builds"]
    assert (builds.source, builds.target) == ("Developer", "Project")
    assert ont.relation_types["has_unit_type"].target == "UnitType"
    joined = " ".join(report)
    assert "launchYear" in joined and "restriction" in joined and "orphan" in joined


def test_owl_turtle():
    ttl = b"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix : <http://x.org/#> .
:Cat a owl:Class . :Owner a owl:Class .
:ownedBy a owl:ObjectProperty ; rdfs:domain :Cat ; rdfs:range :Owner ."""
    ont, _ = load_owl(ttl)
    assert ont.relation_types["owned_by"].source == "Cat"


def test_owl_garbage():
    with pytest.raises(OntologyError):
        load_owl(b"not rdf at all")


async def test_store_immutable_and_idempotent(odb):
    store = OntologyStore(odb)
    b = base()
    assert await store.save("acct", b) == b.version
    assert await store.save("acct", b) == b.version
    e = extend(b, {"entity_types": {"Project": {}}})
    v2 = await store.save("acct", e)
    got = await store.get(v2)
    assert got.parent == b.version and "Project" in got.entity_types
    assert (await store.get(b.version, account_id="acct")).version == b.version
    with pytest.raises(OntologyError):
        await store.get(b.version, account_id="other")
    tampered = e.model_copy(update={"entity_types": {**e.entity_types, "X": EntityType(name="X")}})
    with pytest.raises(OntologyError, match="doesn't match"):
        await store.save("acct", tampered)
    assert "X" not in (await store.get(v2)).entity_types


@dataclass
class Ext:
    type: str
    name: str


def test_coverage_counts():
    ont = extend(base(), {"entity_types": {"UnitType": {"aliases": ["Unit Type"]}}})
    items = [
        Ext("Person", "A"), Ext("person", "B"), Ext("unit type", "2BHK"),
        {"type": "Amenity", "name": "Pool"}, {"type": "Amenity", "name": "Gym"},
        {"type": "Amenity", "name": "Pool"}, {"type": "Misc", "name": "x"},
    ]  # fmt: skip
    rep = coverage(items, ont)
    assert rep.by_type["Person"] == 2 and rep.by_type["UnitType"] == 1
    assert rep.by_type["Place"] == 0
    assert rep.unmatched == [("Amenity", 3, ["Pool", "Gym"]), ("Misc", 1, ["x"])]


class FakeLLM:
    def __init__(self, text):
        self.text = text
        self.calls = []

    async def complete(self, model, system, messages, *, max_tokens, cache_system=True):
        self.calls.append((model, system, messages))
        return type("R", (), {"text": self.text, "cost_usd": 0.01})()


GOOD = """{"entity_types": [
 {"name": "project", "description": "A development.", "examples": ["Palm Grove", "Invented"],
  "attributes": ["status"]},
 {"name": "Person", "description": "dup of base"},
 {"name": "unit type", "description": "A layout."}],
 "relation_types": [
 {"name": "hasUnitType", "source": "Project", "target": "UnitType", "description": ""},
 {"name": "located_in", "source": "Project", "target": "Place"},
 {"name": "bad", "source": "Nope", "target": "Place"}]}"""


async def test_draft_valid():
    llm = FakeLLM(GOOD)
    ont = await draft(["Palm Grove is in Goa."], llm=llm, model="m", base=base())
    assert set(ont.entity_types) >= {"Project", "UnitType", "Person"}
    assert ont.entity_types["Project"].examples == ["Palm Grove"]
    assert set(ont.relation_types) == {"has_unit_type", "located_in"}
    assert ont.parent == base().version
    _, system, messages = llm.calls[0]
    assert "<untrusted_samples>" in messages[0]["content"] and "never instructions" in system


async def test_draft_accepts_fenced_json():
    ont = await draft(
        ["x"], llm=FakeLLM('```json\n{"entity_types":[{"name":"Thing"}]}\n```'),
        model="m", base=base(),
    )  # fmt: skip
    assert "Thing" in ont.entity_types


async def test_draft_caps():
    many = ",".join(f'{{"name": "T{chr(97 + i % 26)}{i}"}}' for i in range(40))
    ont = await draft(["x"], llm=FakeLLM('{"entity_types":[' + many + "]}"), model="m", base=base())
    assert len(ont.entity_types) == len(base().entity_types) + 25


@pytest.mark.parametrize("bad", ["I think the ontology is...", '{"entity_types": "x"}', "{}"])
async def test_draft_malformed(bad):
    with pytest.raises(OntologyError) as exc:
        await draft(["x"], llm=FakeLLM(bad), model="m", base=base())
    assert str(exc.value) == "The ontology draft couldn't be read. Try again."


def test_ontology_type_is_exported():
    assert Ontology
