"""The built-in `platform` connector: memory and knowledge actions (ADR 0008 §1, #81).

Specs use them through ordinary connector nodes, so they get the permissions,
budgets, retries, approvals and traces every connector call has:

```yaml
connectors:
  kb:
    connector_id: platform
    version: 1.0.0
    actions: [knowledge.search]
permissions:
  connector_actions: [kb.knowledge.search]
  knowledge: read
```

They run inside the platform, against the run's tenant (ADR 0007), never in
the connector runtime. The validator ties each one to the spec's `memory`,
`knowledge` and `permissions` sections.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PLATFORM_CONNECTOR = "platform"
PLATFORM_VERSION = "1.0.0"

_CITATION = {
    "type": "object",
    "required": ["source_id", "source_name", "version", "chunk_index"],
    "properties": {
        "source_id": {"type": "string"},
        "source_key": {"type": ["string", "null"]},
        "source_name": {"type": "string"},
        "version": {"type": "integer"},
        "chunk_index": {"type": "integer"},
        "page": {"type": ["integer", "null"]},
    },
}


@dataclass(frozen=True)
class CatalogAction:
    name: str
    description: str
    writes: bool
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)


PLATFORM_ACTIONS: dict[str, CatalogAction] = {
    a.name: a
    for a in (
        CatalogAction(
            "knowledge.search",
            "Search the agent's knowledge sources, filtered by the caller's access.",
            writes=False,
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "required": ["results", "citations", "keyword_only"],
                "properties": {
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["text", "headings", "source_name", "citation"],
                            "properties": {
                                "text": {"type": "string"},
                                "headings": {"type": "array", "items": {"type": "string"}},
                                "source_name": {"type": "string"},
                                "score": {"type": "number"},
                                "citation": _CITATION,
                            },
                        },
                    },
                    "citations": {"type": "array", "items": _CITATION},
                    "keyword_only": {"type": "boolean"},
                },
            },
        ),
        CatalogAction(
            "memory.read",
            "Recall what the agent remembers about the caller, in permitted categories.",
            writes=False,
            input_schema={
                "type": "object",
                "properties": {
                    "categories": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "required": ["memories"],
                "properties": {
                    "memories": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["id", "category", "content"],
                            "properties": {
                                "id": {"type": "string"},
                                "category": {"type": "string"},
                                "content": {"type": "string"},
                                "source": {"type": "string"},
                                "confidence": {"type": ["number", "null"]},
                                "created_at": {"type": "string"},
                            },
                        },
                    }
                },
            },
        ),
        CatalogAction(
            "memory.write",
            "Remember a fact or preference about the caller, in a permitted category.",
            writes=True,
            input_schema={
                "type": "object",
                "required": ["category", "content"],
                "properties": {
                    "category": {"type": "string"},
                    "content": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "needs_confirmation": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "required": ["memory_id", "status"],
                "properties": {
                    "memory_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["active", "pending_confirmation"]},
                },
            },
        ),
    )
}
