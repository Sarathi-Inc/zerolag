"""Load an ontology from YAML or OWL (RDF/XML or Turtle)."""

import codecs
import re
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


MAX_OWL_BYTES = 5 * 1024 * 1024
MAX_ENTITY_DECLS = 200
MAX_EXPANDED_BYTES = 10 * 1024 * 1024
_REFERENCE = re.compile(r"&([\w.:-]+);")
_PREDEFINED = {"amp", "lt", "gt", "quot", "apos"}
REFUSED = "This ontology file uses features Zerolag doesn't accept."
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_ENTITY = re.compile(r"<!ENTITY\s+([\w.:-]+)\s+(?:\"([^\"&%]*)\"|'([^'&%]*)')\s*>")
_DOCTYPE = re.compile(r"<!DOCTYPE\s+[\w.:-]+\s*\[(.*?)\]\s*>", re.DOTALL | re.IGNORECASE)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_XML_DECL = re.compile(
    r"^\s*<\?xml[^>]*?encoding\s*=\s*[\"']([\w.:-]+)[\"'][^>]*\?>", re.IGNORECASE
)


def _decode(data: bytes) -> str:
    """Decode by BOM or XML declaration (default UTF-8)."""
    encoding = None
    for bom, name in _BOMS:
        if data.startswith(bom):
            encoding = name
            break
    if encoding is None and data[:2] in (b"<\x00", b"\x00<"):
        encoding = "utf-16-le" if data[:2] == b"<\x00" else "utf-16-be"
    if encoding is None and data[:4] in (b"<\x00\x00\x00", b"\x00\x00\x00<"):
        encoding = "utf-32-le" if data[:1] == b"<" else "utf-32-be"
    if encoding is None:
        m = _XML_DECL.match(data[:300].decode("ascii", "ignore"))
        encoding = m.group(1) if m else "utf-8"
    try:
        return data.decode(encoding)
    except (LookupError, UnicodeDecodeError) as exc:
        raise OntologyError("The ontology file's text encoding couldn't be read.") from exc


def _safe_bytes(data: bytes) -> bytes:
    """Decode, refuse unsafe DOCTYPE/ENTITY use, expand shorthands ourselves, return UTF-8.

    The parser never sees a DOCTYPE, so it never expands entities.
    """
    text = _decode(data)
    if re.search(r"<!(?:DOCTYPE|ENTITY)", text, re.IGNORECASE):
        block = _DOCTYPE.search(text)
        rest = _COMMENT.sub("", block.group(1)) if block else None
        decls = _ENTITY.findall(rest) if rest is not None else []
        if rest is not None:
            rest = _ENTITY.sub("", rest)
        if (
            block is None
            or rest.strip()
            or len(decls) > MAX_ENTITY_DECLS
            or len(re.findall(r"<!DOCTYPE", text, re.IGNORECASE)) != 1
            or len(re.findall(r"<!ENTITY", text, re.IGNORECASE)) != len(decls)
        ):
            raise OntologyError(REFUSED)
        values = {name: dq or sq for name, dq, sq in decls}
        text = _expand(text[: block.start()] + text[block.end() :], values)
    text = _XML_DECL.sub(lambda m: m.group(0).replace(m.group(1), "utf-8"), text, count=1)
    return text.encode("utf-8")


def _expand(text: str, values: dict[str, str]) -> str:
    """Replace `&name;` for declared names, stopping before the result gets too large."""
    parts: list[str] = []
    size = pos = 0
    for m in _REFERENCE.finditer(text):
        name = m.group(1)
        if name in _PREDEFINED or name not in values:
            continue
        chunk = text[pos : m.start()]
        size += len(chunk) + len(values[name])
        if size > MAX_EXPANDED_BYTES:
            raise OntologyError("This ontology file is too large once expanded.")
        parts.append(chunk)
        parts.append(values[name])
        pos = m.end()
    parts.append(text[pos:])
    return "".join(parts)


def _local(iri: str) -> str:
    return iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def load_owl(data: bytes) -> tuple[Ontology, list[str]]:
    from rdflib import OWL, RDF, RDFS, BNode, Graph, URIRef

    if len(data) > MAX_OWL_BYTES:
        raise OntologyError("The OWL file is too large. The limit is 5 MB.")
    data = _safe_bytes(data)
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
    taken: dict[str, URIRef] = {}
    entities: list[EntityType] = []
    for c in classes:
        name = pascal_case(_local(str(c)))
        if not name or not name[0].isalpha():
            report.append(f"Skipped the class {c}: its name can't be used.")
            continue
        if name in taken:
            report.append(f"Skipped the class {c}: {name} is already defined by {taken[name]}.")
            continue
        taken[name] = c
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
    if not classes:
        report.append("No classes were found.")
    has_restriction = any(True for _ in graph.subjects(RDF.type, OWL.Restriction))
    if has_restriction and not any("restriction" in line for line in report):
        report.append("Ignored restrictions: they are not supported.")

    for p in sorted(graph.subjects(RDF.type, OWL.DatatypeProperty)):
        report.append(
            f"Ignored the datatype property {_local(str(p))}: attributes are not imported."
        )
    relations: list[RelationType] = []
    seen_relations: set[str] = set()
    for p in sorted(
        s for s in graph.subjects(RDF.type, OWL.ObjectProperty) if isinstance(s, URIRef)
    ):
        name = snake_case(_local(str(p)))
        label = _local(str(p))
        d_all = sorted(graph.objects(p, RDFS.domain))
        r_all = sorted(graph.objects(p, RDFS.range))
        domains = sorted(iri_to_name[d] for d in d_all if d in iri_to_name)
        ranges = sorted(iri_to_name[r] for r in r_all if r in iri_to_name)
        if not name:
            report.append(f"Skipped the property {label}: its name can't be used.")
            continue
        missing = None
        if not domains:
            missing = (
                f"its domain class {_local(str(d_all[0]))} isn't defined."
                if d_all
                else "it has no domain."
            )
        elif not ranges:
            missing = (
                f"its range class {_local(str(r_all[0]))} isn't defined."
                if r_all
                else "it has no range."
            )
        if missing:
            report.append(f"Skipped the property {label}: {missing}")
            continue
        if name in seen_relations:
            report.append(f"Skipped the property {label}: {name} is already defined by another.")
            continue
        seen_relations.add(name)
        if len(domains) > 1 or len(ranges) > 1:
            report.append(f"Used only the alphabetically first domain and range of {label}.")
        relations.append(
            RelationType(
                name=name, source=domains[0], target=ranges[0], description=describe(p, str(p))
            )
        )
    return build(None, entities, relations), report
