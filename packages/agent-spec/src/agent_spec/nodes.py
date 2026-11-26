"""Workflow node types (technical guide §6, ADRs 0002 to 0004).

These models enforce the *shape* of each node. `on_success` is optional because a
node with no success edge ends its `parallel` branch or `foreach` body (ADR 0002);
at the top level of a workflow the semantic validator requires it.

Graph rules (reachability, cycles, visibility, type compatibility, valid
join/failure-policy pairs) belong to the semantic validator.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Discriminator, Field, Tag, model_validator

from .common import Identifier, JsonSchema, NodeId, PositiveInt, SpecModel
from .refs import ReferenceStr

# ---------------------------------------------------------------------------
# Input mappings (ADR 0004): every value is an explicit reference or constant.
# ---------------------------------------------------------------------------


class Ref(SpecModel):
    """A value read from a data reference, e.g. `{ ref: input.amount }`."""

    ref: ReferenceStr


class Const(SpecModel):
    """A literal JSON value, e.g. `{ const: "Your receipt" }`."""

    const: Any


def _item_kind(value: Any) -> str | None:
    if isinstance(value, Ref | Const):
        return "ref" if isinstance(value, Ref) else "const"
    if isinstance(value, dict):
        if "ref" in value:
            return "ref"
        if "const" in value:
            return "const"
    return None


ItemValue = Annotated[
    Annotated[Ref, Tag("ref")] | Annotated[Const, Tag("const")],
    Discriminator(
        _item_kind,
        custom_error_type="invalid_mapping",
        custom_error_message="expected { ref: <reference> } or { const: <value> }",
    ),
]
MAX_LIST_ITEMS = 50


class ListValue(SpecModel):
    """A list built from references and constants, in order, e.g.
    `{ list: [{ ref: nodes.attach.output }] }` (ADR 0004, amended in #247). An item that's
    an absent optional reference is left out. Lists don't nest: a list of lists, or an
    object with references inside, is a `transform` node's job."""

    list: tuple[ItemValue, ...] = Field(min_length=1, max_length=MAX_LIST_ITEMS)


def _mapping_kind(value: Any) -> str | None:
    if isinstance(value, ListValue):
        return "list"
    if isinstance(value, dict) and "list" in value:
        return "list"
    return _item_kind(value)


MappingValue = Annotated[
    Annotated[Ref, Tag("ref")] | Annotated[Const, Tag("const")] | Annotated[ListValue, Tag("list")],
    Discriminator(
        _mapping_kind,
        custom_error_type="invalid_mapping",
        custom_error_message=(
            "expected { ref: <reference> }, { const: <value> } or { list: [<ref or const>, ...] }"
        ),
    ),
]
Mapping = dict[Identifier, MappingValue]


# ---------------------------------------------------------------------------
# Common node fields
# ---------------------------------------------------------------------------


class NodeBase(SpecModel):
    """Fields every node declares (§6)."""

    id: NodeId
    description: str | None = None


class ExecutableNode(NodeBase):
    """A node that does work and can therefore fail, time out or be retried."""

    timeout_seconds: PositiveInt | None = None
    retry_policy: Identifier | None = Field(
        default=None, description="Name of an entry in the spec's retry_policies."
    )
    max_output_bytes: PositiveInt | None = None
    permissions: tuple[str, ...] = Field(
        default=(), description="Permissions this node requires, from the spec's permissions."
    )
    side_effects: bool = Field(
        default=False, description="Whether the node can cause external side effects."
    )
    on_failure: NodeId | None = Field(
        default=None,
        description="Node to run if this node fails. Without it, a failure ends the run.",
    )


# ---------------------------------------------------------------------------
# The 11 node types
# ---------------------------------------------------------------------------


class StartNode(NodeBase):
    """Entry point. Exactly one per workflow; its data is `input.*`."""

    type: Literal["start"]
    on_success: NodeId


class EndNode(NodeBase):
    """Terminal node. Its mapping builds the result checked against `contract.output`."""

    type: Literal["end"]
    output: Mapping = Field(default_factory=dict)


class TransformNode(ExecutableNode):
    """Deterministic reshaping of data. No arbitrary code.

    V1 transforms only map references and constants into a new object. Computed
    transforms need a separate ADR (see ADR 0003, Consequences).
    """

    type: Literal["transform"]
    output: Mapping
    output_schema: JsonSchema
    on_success: NodeId | None = None


class ModelNode(ExecutableNode):
    """A bounded, schema-constrained model task."""

    type: Literal["model"]
    model: Identifier = Field(description="Name of an entry in the spec's models.")
    instructions: str = Field(min_length=1)
    input: Mapping = Field(
        default_factory=dict,
        description="Structured data passed to the model, kept separate from instructions.",
    )
    output_schema: JsonSchema
    max_output_tokens: PositiveInt
    on_success: NodeId | None = None


class ConnectorNode(ExecutableNode):
    """Calls one approved connector action."""

    type: Literal["connector"]
    connector: Identifier = Field(description="Name of an entry in the spec's connectors.")
    action: str = Field(min_length=1)
    input: Mapping = Field(default_factory=dict)
    output_schema: JsonSchema
    on_success: NodeId | None = None


class ConditionCase(SpecModel):
    when: str = Field(min_length=1, description="CEL expression (ADR 0003); must be bool.")
    next: NodeId


class ConditionNode(NodeBase):
    """Branches on validated data. Ordered cases, first match wins (ADR 0003)."""

    type: Literal["condition"]
    cases: tuple[ConditionCase, ...] = Field(min_length=1)
    default: NodeId
    on_failure: NodeId | None = None


class JoinPolicy(StrEnum):
    ALL_SUCCESS = "all_success"
    ANY_SUCCESS = "any_success"
    BEST_EFFORT = "best_effort"


class FailurePolicy(StrEnum):
    FAIL_FAST = "fail_fast"
    WAIT_ALL = "wait_all"


class Scope(SpecModel):
    """A nested sub-graph: a `parallel` branch or a `foreach` body."""

    entry: NodeId
    nodes: tuple[ScopedNode, ...] = Field(min_length=1)
    output: ReferenceStr = Field(description="Reference to this scope's result.")

    @model_validator(mode="after")
    def _entry_is_in_scope(self) -> Scope:
        if self.entry not in {n.id for n in self.nodes}:
            raise ValueError(f"entry '{self.entry}' is not one of this scope's nodes")
        return self


class Branch(Scope):
    id: NodeId


class ParallelNode(NodeBase):
    """Runs independent branches and owns their join (ADR 0002)."""

    type: Literal["parallel"]
    max_concurrency: PositiveInt
    join: JoinPolicy
    failure_policy: FailurePolicy
    timeout_seconds: PositiveInt | None = None
    branches: tuple[Branch, ...] = Field(min_length=2)
    on_success: NodeId | None = None
    on_failure: NodeId | None = None


class ForeachBudget(SpecModel):
    """Aggregate budget across all items of one foreach."""

    max_cost_credits: float = Field(gt=0)
    max_connector_calls: PositiveInt | None = None


class ForeachNode(NodeBase):
    """Iterates over a bounded collection. Items are `each.<id>.item` (ADR 0004)."""

    type: Literal["foreach"]
    items: ReferenceStr
    item_key: ReferenceStr = Field(
        description="Stable per-item key, e.g. `each.<id>.item.invoice_id`."
    )
    max_items: PositiveInt
    max_concurrency: PositiveInt
    budget: ForeachBudget
    body: Scope
    on_success: NodeId | None = None
    on_failure: NodeId | None = None


class ApprovalNode(NodeBase):
    """Pauses for a human decision bound to an exact action payload (§10)."""

    type: Literal["approval"]
    payload: Mapping = Field(
        min_length=1, description="The exact action payload; its hash binds the approval."
    )
    approver_roles: tuple[Identifier, ...] = Field(min_length=1)
    expires_after_seconds: PositiveInt
    on_success: NodeId | None = Field(default=None, description="Taken when approved.")
    on_rejected: NodeId
    on_failure: NodeId | None = Field(default=None, description="Taken on expiry or error.")


class WaitNode(NodeBase):
    """Waits for a named signal or event, up to a deadline."""

    type: Literal["wait"]
    signal: Identifier
    deadline_seconds: PositiveInt
    output_schema: JsonSchema | None = None
    on_success: NodeId | None = None
    on_timeout: NodeId


class EmitNode(ExecutableNode):
    """Publishes a result or event to a declared destination."""

    type: Literal["emit"]
    destination: str = Field(min_length=1)
    payload: Mapping
    on_success: NodeId | None = None


# Nodes allowed anywhere, including inside branches and foreach bodies.
ScopedNode = Annotated[
    TransformNode
    | ModelNode
    | ConnectorNode
    | ConditionNode
    | ParallelNode
    | ForeachNode
    | ApprovalNode
    | WaitNode
    | EmitNode,
    Field(discriminator="type"),
]

# Nodes allowed at the top level of a workflow.
Node = Annotated[
    StartNode
    | EndNode
    | TransformNode
    | ModelNode
    | ConnectorNode
    | ConditionNode
    | ParallelNode
    | ForeachNode
    | ApprovalNode
    | WaitNode
    | EmitNode,
    Field(discriminator="type"),
]

NODE_TYPES = (
    "start",
    "end",
    "transform",
    "model",
    "connector",
    "condition",
    "parallel",
    "foreach",
    "approval",
    "wait",
    "emit",
)

Scope.model_rebuild()
Branch.model_rebuild()
ParallelNode.model_rebuild()
ForeachNode.model_rebuild()
