"""Shared building blocks for the agent spec models."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

# CEL keywords and reserved words (cel-spec, "Syntax"). Node IDs appear inside
# CEL field selections (ADR 0003, ADR 0004), so they cannot be any of these.
CEL_RESERVED_WORDS = frozenset(
    {
        # literals and operators
        "false",
        "in",
        "null",
        "true",
        # reserved for future use
        "as",
        "break",
        "const",
        "continue",
        "else",
        "for",
        "function",
        "if",
        "import",
        "let",
        "loop",
        "namespace",
        "package",
        "return",
        "var",
        "void",
        "while",
    }
)

SCHEMA_VERSION = "0.2.0"
"""Version of the agent spec schema this package implements."""

IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]*$"
NODE_ID_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
SEMVER_PATTERN = (
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
SHA256_DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"


def _not_reserved(value: str) -> str:
    if value in CEL_RESERVED_WORDS:
        raise ValueError(f"'{value}' is a CEL reserved word and cannot be used as an ID")
    return value


NodeId = Annotated[
    str,
    StringConstraints(pattern=NODE_ID_PATTERN),
    AfterValidator(_not_reserved),
]
"""Node ID: unique across the workflow, never a CEL reserved word (ADR 0004)."""

Identifier = Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN, max_length=63)]
"""Generic lowercase identifier for named entries (models, connectors, policies)."""

SemVer = Annotated[str, StringConstraints(pattern=SEMVER_PATTERN)]
Sha256Digest = Annotated[str, StringConstraints(pattern=SHA256_DIGEST_PATTERN)]

JsonSchema = Annotated[dict[str, Any], Field(json_schema_extra={"format": "json-schema"})]
"""A JSON Schema document. Meta-schema validation happens in the structural validator."""

PositiveInt = Annotated[int, Field(gt=0)]


class SpecModel(BaseModel):
    """Base for every spec model: unknown fields are rejected and instances are immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CanonicalError(StrEnum):
    """Canonical error codes (technical guide §13)."""

    INVALID_INPUT = "invalid_input"
    NOT_AUTHENTICATED = "not_authenticated"
    NOT_AUTHORIZED = "not_authorized"
    CONNECTION_REQUIRED = "connection_required"
    RATE_LIMITED = "rate_limited"
    BUDGET_EXCEEDED = "budget_exceeded"
    LIMIT_REACHED = "limit_reached"
    APPROVAL_REQUIRED = "approval_required"
    EXECUTION_NOT_FOUND = "execution_not_found"
    EXECUTION_CANCELLED = "execution_cancelled"
    EXECUTION_TIMED_OUT = "execution_timed_out"
    CONNECTOR_ERROR = "connector_error"
    MODEL_PROVIDER_ERROR = "model_provider_error"
    INTERNAL_ERROR = "internal_error"
