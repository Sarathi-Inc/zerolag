"""Knowledge graph: ontology-guided extraction, the account graph and its scoped view."""

from zerolag_knowledge.graph.extract import (
    ESCALATE_MODEL,
    EXTRACT_MODEL,
    Extraction,
    FactDraft,
    Mention,
    build_system_prefix,
    extract,
)
from zerolag_knowledge.graph.resolve import MentionIn, normalise, resolve
from zerolag_knowledge.graph.skip import doc_repeats, should_skip
from zerolag_knowledge.graph.store import delete_document, store_extraction
from zerolag_knowledge.graph.view import (
    attr_values_in_scope,
    facts_in_scope,
    invalidate,
    visible_entities,
    visible_facts,
)

__all__ = [
    "ESCALATE_MODEL",
    "EXTRACT_MODEL",
    "Extraction",
    "FactDraft",
    "Mention",
    "MentionIn",
    "attr_values_in_scope",
    "build_system_prefix",
    "delete_document",
    "doc_repeats",
    "extract",
    "facts_in_scope",
    "invalidate",
    "normalise",
    "resolve",
    "should_skip",
    "store_extraction",
    "visible_entities",
    "visible_facts",
]
