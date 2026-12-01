"""How well an ontology covers what was extracted."""

import re
from dataclasses import dataclass, field

from zerolag_ontology.model import Ontology


@dataclass
class CoverageReport:
    by_type: dict[str, int] = field(default_factory=dict)
    unmatched: list[tuple[str, int, list[str]]] = field(default_factory=list)


def _key(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.lower())


def _fields(item) -> tuple[str, str]:
    if isinstance(item, dict):
        return str(item.get("type", "")), str(item.get("name", ""))
    return str(getattr(item, "type", "")), str(getattr(item, "name", ""))


def coverage(extractions, ontology: Ontology) -> CoverageReport:
    """Count extracted entities per ontology type, and list labels the ontology doesn't know.

    Each extraction is a dict or object with `type` and `name`. Types match case-insensitively,
    ignoring punctuation, by name or alias. Unmatched labels come most frequent first.
    """
    lookup: dict[str, str] = {}
    for name, t in ontology.entity_types.items():
        for label in (name, *t.aliases):
            lookup.setdefault(_key(label), name)
    by_type = dict.fromkeys(ontology.entity_types, 0)
    unmatched: dict[str, tuple[int, list[str]]] = {}
    for item in extractions:
        label, ent = _fields(item)
        hit = lookup.get(_key(label))
        if hit:
            by_type[hit] += 1
            continue
        count, examples = unmatched.get(label, (0, []))
        if ent and ent not in examples and len(examples) < 3:
            examples.append(ent)
        unmatched[label] = (count + 1, examples)
    rows = sorted(((k, c, e) for k, (c, e) in unmatched.items()), key=lambda r: (-r[1], r[0]))
    return CoverageReport(by_type=by_type, unmatched=rows)
