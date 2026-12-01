"""The ontology data model and its canonical form."""

import hashlib
import re
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class OntologyError(Exception):
    """A plain sentence about what is wrong with an ontology. Never raw model or file text."""


_PASCAL = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def defang(text: str) -> str:
    """Angle brackets become single guillemets: untrusted text can't close or open a tag."""
    return text.replace("<", "\u2039").replace(">", "\u203a")


def pascal_case(name: str) -> str:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    return "".join(p[0].upper() + p[1:] for p in parts)


def snake_case(name: str) -> str:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name.strip())
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", spaced)
    return "_".join(p for p in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if p)


class EntityType(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    examples: list[str] = Field(default_factory=list)
    attributes: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    mode: Literal["annotate", "strict"] = "annotate"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _PASCAL.match(v):
            raise ValueError(f"The entity type name {v!r} must be PascalCase.")
        return v


class RelationType(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    source: str
    target: str
    description: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _SNAKE.match(v):
            raise ValueError(f"The relation name {v!r} must be snake_case.")
        return v


class Ontology(BaseModel):
    version: str = ""
    parent: str | None = None
    entity_types: dict[str, EntityType] = Field(default_factory=dict)
    relation_types: dict[str, RelationType] = Field(default_factory=dict)

    def content(self) -> dict:
        """The version-independent content, with sorted keys."""
        return {
            "entity_types": {
                n: t.model_dump(exclude={"name"}) for n, t in sorted(self.entity_types.items())
            },
            "relation_types": {
                n: t.model_dump(exclude={"name"}) for n, t in sorted(self.relation_types.items())
            },
        }

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.content(), sort_keys=True, allow_unicode=True)

    def with_version(self, parent: str | None = None) -> "Ontology":
        digest = hashlib.sha256(self.to_yaml().encode()).hexdigest()[:16]
        return self.model_copy(update={"version": digest, "parent": parent})


def validate_ontology(ont: Ontology) -> None:
    for name, t in ont.entity_types.items():
        if t.name != name:
            raise OntologyError(f"The entity type {name} has a mismatched name.")
    for name, r in ont.relation_types.items():
        if r.name != name:
            raise OntologyError(f"The relation {name} has a mismatched name.")
        for end in (r.source, r.target):
            if end not in ont.entity_types:
                raise OntologyError(
                    f"The relation {name} refers to {end}, which is not an entity type."
                )


def build(
    parent: str | None, entities: list[EntityType], relations: list[RelationType]
) -> Ontology:
    ont = Ontology(
        entity_types={e.name: e for e in entities},
        relation_types={r.name: r for r in relations},
    )
    validate_ontology(ont)
    return ont.with_version(parent)


def from_content(data: object, parent: str | None = None, *, partial: bool = False) -> Ontology:
    """Build a versioned ontology from the mapping form used in YAML."""
    if not isinstance(data, dict):
        raise OntologyError("The ontology must be a mapping with entity_types and relation_types.")
    unknown = set(data) - {"entity_types", "relation_types", "version", "parent"}
    if unknown:
        raise OntologyError(f"The ontology has unknown sections: {', '.join(sorted(unknown))}.")
    for section in ("entity_types", "relation_types"):
        if data.get(section) is not None and not isinstance(data[section], dict):
            raise OntologyError(f"The {section} section must be a mapping of names to details.")
    ents, rels, problems = [], [], []

    def make(cls, name, body):
        try:
            return cls(name=name, **(body or {}))
        except ValidationError as exc:
            for err in exc.errors():
                msg = str(err.get("msg", "")).removeprefix("Value error, ")
                loc = ".".join(str(x) for x in err.get("loc", ()) if x != "name")
                problems.append(msg if "must be" in msg else f"{name} {loc}: {msg}")
        except (TypeError, AttributeError):
            problems.append(f"{name} must be a mapping.")

    for name, body in (data.get("entity_types") or {}).items():
        if (item := make(EntityType, name, body)) is not None:
            ents.append(item)
    for name, body in (data.get("relation_types") or {}).items():
        if (item := make(RelationType, name, body)) is not None:
            rels.append(item)
    if problems:
        raise OntologyError("The ontology is not valid: " + " ".join(dict.fromkeys(problems)))
    if partial:
        return Ontology(
            entity_types={e.name: e for e in ents}, relation_types={r.name: r for r in rels}
        )
    return build(parent, ents, rels)
