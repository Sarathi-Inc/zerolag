"""Top-level agent spec (technical guide §6)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator

from .common import (
    SCHEMA_VERSION,
    CanonicalError,
    Identifier,
    JsonSchema,
    PositiveInt,
    SemVer,
    Sha256Digest,
    SpecModel,
)
from .nodes import Node, StartNode
from .triggers import Trigger

AGENT_ID_PATTERN = r"^[a-z][a-z0-9_-]{2,62}$"
MAX_MESSAGE_CHARACTERS = 8000  # one chat message (ADR 0020 §1)


class ChatHistory(SpecModel):
    """How much of the conversation each message's run gets: the newest, within both."""

    max_messages: int = Field(default=20, ge=0, le=200)
    max_characters: int = Field(default=24000, ge=0, le=500000)


class Chat(SpecModel):
    """A chat agent (ADR 0020): each message is one run, given the conversation so far."""

    reply: Identifier  # the model node whose output is {reply: string}: what streams
    history: ChatHistory = Field(default_factory=ChatHistory)


class Metadata(SpecModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    tags: tuple[str, ...] = ()
    owner: str = Field(min_length=1)


class Contract(SpecModel):
    """JSON Schemas for the caller's input and the final result."""

    input: JsonSchema
    output: JsonSchema


class Workflow(SpecModel):
    nodes: tuple[Node, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _one_start(self) -> Workflow:
        starts = sum(isinstance(n, StartNode) for n in self.nodes)
        if starts != 1:
            raise ValueError(f"a workflow needs exactly one start node, found {starts}")
        return self


class ModelConfig(SpecModel):
    """Exact provider and model. Aliases are resolved before publishing (§14)."""

    provider: Identifier
    model_id: str = Field(min_length=1)
    fallbacks: tuple[ModelFallback, ...] = Field(
        default=(), description="Failover targets; failover happens only if listed here."
    )


class ModelFallback(SpecModel):
    provider: Identifier
    model_id: str = Field(min_length=1)


class ConnectorUse(SpecModel):
    """A catalog connector this agent may use. The connection is bound at run time."""

    connector_id: Identifier
    version: SemVer
    actions: tuple[str, ...] = Field(min_length=1)
    scopes: tuple[str, ...] = ()


class MemoryPolicy(SpecModel):
    categories: tuple[Identifier, ...] = Field(min_length=1)
    retention_days: PositiveInt
    max_records_per_retrieval: PositiveInt = 20


class KnowledgeSource(SpecModel):
    source_id: str = Field(min_length=1)


class KnowledgeConfig(SpecModel):
    sources: tuple[KnowledgeSource, ...] = Field(min_length=1)
    top_k: PositiveInt = 8


class Access(StrEnum):
    NONE = "none"
    READ = "read"
    READ_WRITE = "read_write"


class Permissions(SpecModel):
    """Tool, data and side-effect permissions. Least privilege by default."""

    connector_actions: tuple[str, ...] = Field(
        default=(), description="Allowed actions as `<connector>.<action>`."
    )
    memory: Access = Access.NONE
    knowledge: Literal[Access.NONE, Access.READ] = Access.NONE
    side_effects: bool = False


class Limits(SpecModel):
    """Upper bounds for one run. Plan limits may be stricter, never looser (§14)."""

    max_duration_seconds: PositiveInt
    max_cost_credits: float = Field(gt=0)
    max_model_tokens: PositiveInt
    max_connector_calls: PositiveInt
    max_parallel_nodes: PositiveInt
    max_payload_bytes: PositiveInt
    max_nesting_depth: PositiveInt
    max_expression_length: PositiveInt
    max_expression_depth: PositiveInt


class RetryPolicy(SpecModel):
    max_attempts: PositiveInt
    initial_backoff_ms: PositiveInt
    max_backoff_ms: PositiveInt
    backoff_multiplier: float = Field(default=2.0, ge=1.0)
    jitter: bool = True
    retryable_errors: tuple[CanonicalError, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _backoff_bounds(self) -> RetryPolicy:
        if self.max_backoff_ms < self.initial_backoff_ms:
            raise ValueError("max_backoff_ms must be >= initial_backoff_ms")
        return self


class ApprovalRule(SpecModel):
    """A connector action that always needs human approval."""

    connector_action: str = Field(min_length=1)
    approver_roles: tuple[Identifier, ...] = Field(min_length=1)
    expires_after_seconds: PositiveInt


class TestKind(StrEnum):
    FUNCTIONAL = "functional"
    NEGATIVE = "negative"
    SECURITY = "security"
    CONNECTOR_CALL = "connector_call"


class SpecTest(SpecModel):
    id: Identifier
    kind: TestKind
    input: dict[str, Any]
    mocks: dict[str, Any] = Field(
        default_factory=dict, description="Mocked connector and model responses by node ID."
    )
    expect: dict[str, Any] = Field(
        description="Expected outcome, path and side effects; the test harness defines the format."
    )


class DeployProfile(StrEnum):
    SCALE_TO_ZERO = "scale_to_zero"
    WARM_POOL = "warm_pool"
    DEDICATED = "dedicated"


class Deploy(SpecModel):
    runtime_class: Identifier = "standard"
    profile: DeployProfile = DeployProfile.SCALE_TO_ZERO


class SkillUse(SpecModel):
    id: str = Field(min_length=1)
    version: SemVer
    content_hash: Sha256Digest


class ArtifactRef(SpecModel):
    name: str = Field(min_length=1)
    digest: Sha256Digest


class AgentSpec(SpecModel):
    """One immutable version of an agent (technical guide §6)."""

    schema_version: Literal[SCHEMA_VERSION] = SCHEMA_VERSION
    id: str = Field(pattern=AGENT_ID_PATTERN)
    version: SemVer
    metadata: Metadata
    contract: Contract
    workflow: Workflow
    models: dict[Identifier, ModelConfig] = Field(default_factory=dict)
    connectors: dict[Identifier, ConnectorUse] = Field(default_factory=dict)
    memory: MemoryPolicy | None = None
    knowledge: KnowledgeConfig | None = None
    permissions: Permissions = Field(default_factory=Permissions)
    limits: Limits
    retry_policies: dict[Identifier, RetryPolicy] = Field(default_factory=dict)
    approvals: tuple[ApprovalRule, ...] = ()
    tests: tuple[SpecTest, ...] = ()
    deploy: Deploy = Field(default_factory=Deploy)
    skills_used: tuple[SkillUse, ...] = ()
    artifacts: tuple[ArtifactRef, ...] = ()
    # How it starts itself (ADR 0018): declared here, turned on by a person.
    triggers: dict[Identifier, Trigger] = Field(default_factory=dict)
    chat: Chat | None = None


ModelConfig.model_rebuild()

__all__ = [
    "AgentSpec",
    "ApprovalRule",
    "ArtifactRef",
    "ConnectorUse",
    "Contract",
    "Deploy",
    "KnowledgeConfig",
    "Limits",
    "MemoryPolicy",
    "Metadata",
    "ModelConfig",
    "Permissions",
    "RetryPolicy",
    "SkillUse",
    "SpecTest",
    "Workflow",
]
