"""Load an ontology from YAML or OWL (RDF/XML or Turtle)."""

from copy import deepcopy
from functools import lru_cache
from importlib import resources

import yaml

from zerolag_ontology.model import (
    EntityType,
    Ontology,
    OntologyError,
    RelationType,
    build,
    from_content,
    pascal_case,
    snake_case,
)


def load_yaml(text: str) -> tuple[Ontology, list[str]]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OntologyError("The ontology file is not valid YAML.") from exc
    return from_content(data), []


@lru_cache(maxsize=1)
def _base() -> Ontology:
    text = resources.files("zerolag_ontology").joinpath("base.yaml").read_text()
    return from_content(yaml.safe_load(text))


def base() -> Ontology:
    """The shared base ontology every account starts from."""
    return deepcopy(_base())


def extend(parent: Ontology, additions: Ontology | dict) -> Ontology:
    """Add types to `parent`. A byte-identical repeat is a no-op; a different definition raises."""
    if isinstance(additions, dict):
        additions = from_content(additions, partial=True)
    entities = dict(parent.entity_types)
    relations = dict(parent.relation_types)
    for name, t in additions.entity_types.items():
        if name in entities and entities[name] != t:
            raise OntologyError(f"The entity type {name} already exists and can't be redefined.")
        entities[name] = t
    for name, r in additions.relation_types.items():
        if name in relations and relations[name] != r:
            raise OntologyError(f"The relation {name} already exists and can't be redefined.")
        relations[name] = r
    return build(parent.version or None, list(entities.values()), list(relations.values()))


def _local(iri: str) -> str:
    return iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def load_owl(data: bytes) -> tuple[Ontology, list[str]]:
    from rdflib import OWL, RDF, RDFS, BNode, Graph, URIRef

    graph = Graph()
    for fmt in ("xml", "turtle"):
        try:
            graph = Graph()
            graph.parse(data=data, format=fmt)
            break
        except Exception:  # noqa: BLE001 - rdflib raises many parser-specific errors
            graph = None
    if graph is None:
        raise OntologyError("The OWL file couldn't be read as RDF/XML or Turtle.")

    report: list[str] = []

    def describe(node: URIRef, original: str) -> str:
        label = next(graph.objects(node, RDFS.label), None)
        comment = next(graph.objects(node, RDFS.comment), None)
        text = " ".join(str(x) for x in (label, comment) if x)
        return (f"{text} " if text else "") + f"(OWL: {original})"

    classes = sorted(
        {
            c
            for kind in (OWL.Class, RDFS.Class)
            for c in graph.subjects(RDF.type, kind)
            if isinstance(c, URIRef)
        }
    )
    iri_to_name: dict[URIRef, str] = {}
    entities: list[EntityType] = []
    for c in classes:
        name = pascal_case(_local(str(c)))
        if not name or not name[0].isalpha():
            report.append(f"Skipped the class {c}: its name can't be used.")
            continue
        iri_to_name[c] = name
        aliases = []
        label = next(graph.objects(c, RDFS.label), None)
        for a in (_local(str(c)), str(label) if label else ""):
            if a and a != name and a not in aliases:
                aliases.append(a)
        entities.append(EntityType(name=name, description=describe(c, str(c)), aliases=aliases))
        for parent in graph.objects(c, RDFS.subClassOf):
            if isinstance(parent, BNode):
                report.append(f"Ignored a restriction on {name}: restrictions are not supported.")
            else:
                report.append(f"Ignored the subclass link from {name} to {_local(str(parent))}.")
    has_restriction = any(True for _ in graph.subjects(RDF.type, OWL.Restriction))
    if has_restriction and not any("restriction" in line for line in report):
        report.append("Ignored restrictions: they are not supported.")

    for p in sorted(graph.subjects(RDF.type, OWL.DatatypeProperty)):
        report.append(
            f"Ignored the datatype property {_local(str(p))}: attributes are not imported."
        )
    relations: list[RelationType] = []
    for p in sorted(
        s for s in graph.subjects(RDF.type, OWL.ObjectProperty) if isinstance(s, URIRef)
    ):
        name = snake_case(_local(str(p)))
        domains = [iri_to_name.get(d) for d in graph.objects(p, RDFS.domain)]
        ranges = [iri_to_name.get(r) for r in graph.objects(p, RDFS.range)]
        domains = sorted(d for d in domains if d)
        ranges = sorted(r for r in ranges if r)
        if not name or not domains or not ranges:
            report.append(
                f"Skipped the property {_local(str(p))}: it needs a known domain and range."
            )
            continue
        if len(domains) > 1 or len(ranges) > 1:
            report.append(f"Used only the first domain and range of {_local(str(p))}.")
        relations.append(
            RelationType(
                name=name, source=domains[0], target=ranges[0], description=describe(p, str(p))
            )
        )
    return build(None, entities, relations), report
