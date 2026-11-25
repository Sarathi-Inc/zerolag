"""Executor interfaces and fakes.

The engine never talks to providers directly. It hands a call description to an
executor and gets a result or a `NodeError` back. In phase 2 these become
Temporal activities; in tests they are the fakes below.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from .errors import NodeError


@dataclass(frozen=True)
class ModelCall:
    execution_id: str
    node_id: str
    instance: str
    model: str
    provider: str
    model_id: str
    instructions: str
    input: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    max_output_tokens: int
    attempt: int
    tenant_id: str | None = None  # trusted run context (#76), beside the data
    principal_id: str | None = None
    # The spec's failover targets, in order, as "<provider>/<model_id>" (ADR 0011 §1).
    # From the spec, never from data: the proxy fails over only to these.
    fallbacks: tuple[str, ...] = ()
    # The run's pinned prices for this call and its maximum cost (#127), from the
    # trusted rate card, never from data: what the activity holds on the ledger.
    billing: Mapping[str, Any] | None = None
    # A chat agent's reply (ADR 0020 §6): the channel its text streams on, as it comes.
    stream: str | None = None


def stream_channel(tenant_id: str | None, conversation_id: str) -> str:
    """The PostgreSQL channel a conversation's replies stream on (ADR 0020 §6): named
    for its tenant and conversation, so a listener can be there before a message is sent.
    Unguessable without both, and nothing on it is stored."""
    import hashlib

    digest = hashlib.sha256(f"{tenant_id or ''}:{conversation_id}".encode()).hexdigest()
    return f"chat_{digest[:40]}"


@dataclass(frozen=True)
class ConnectorCall:
    execution_id: str
    node_id: str
    instance: str
    connector: str
    action: str
    input: Mapping[str, Any]
    idempotency_key: str
    side_effects: bool
    attempt: int
    # The run's tenant and principal, from trusted platform context only (#76),
    # never from the agent's data. The operation journal scopes operations to them.
    tenant_id: str | None = None
    principal_id: str | None = None
    # For the built-in `platform` connector only: the agent's ID and its memory
    # and knowledge policy, taken from the spec (#81). Like identity, it rides
    # beside the data and can't be set by it.
    platform: Mapping[str, Any] | None = None
    # For catalog connectors (ADR 0009): which catalog entry, from the spec, and
    # which connection, from the run's trusted bindings (acceptance #22). Never
    # from the agent's data.
    connector_id: str | None = None
    connector_version: str | None = None
    connection_id: str | None = None
    # The run's verified package (ADR 0010, #115), from the record: the connector
    # runs this package's code, in the run's sandbox.
    package: str | None = None
    # As on ModelCall (#127): the call's price and maximum cost, for the ledger.
    billing: Mapping[str, Any] | None = None
    # The run's file scope (ADR 0019 §4): the files its input named. A file a step names
    # must be one of these, or one this run's own steps made.
    files: tuple[str, ...] | None = None


@dataclass(frozen=True)
class EmitCall:
    execution_id: str
    node_id: str
    instance: str
    destination: str
    payload: Mapping[str, Any]
    idempotency_key: str
    attempt: int
    tenant_id: str | None = None  # trusted run context (#76), beside the data
    principal_id: str | None = None


@dataclass(frozen=True)
class StepResult:
    output: Any
    cost_credits: float = 0.0
    tokens: int = 0
    # What the provider reported (#127): its event ID and the usage it charged for.
    event_id: str | None = None
    usage: Mapping[str, Any] | None = None


class ModelExecutor(Protocol):
    def run(self, call: ModelCall) -> StepResult: ...


class ConnectorExecutor(Protocol):
    def run(self, call: ConnectorCall) -> StepResult: ...


class EmitExecutor(Protocol):
    def run(self, call: EmitCall) -> StepResult: ...


# --------------------------------------------------------------------- fakes

Response = Any
"""A fake response: a value, a StepResult, an exception to raise, or a callable
taking the call and returning any of those. A list gives one response per
attempt (the last one repeats)."""


@dataclass
class Fake:
    """A scripted executor, keyed by node ID. Records every call it receives."""

    responses: dict[str, Response] = field(default_factory=dict)
    default: Response = None
    calls: list[Any] = field(default_factory=list)
    on_call: Callable[[Any], None] | None = None

    def run(self, call: Any) -> StepResult:
        self.calls.append(call)
        if self.on_call is not None:
            self.on_call(call)
        if call.node_id in self.responses:
            response = self.responses[call.node_id]
        elif self.default is not None:
            response = self.default
        else:
            raise NodeError("internal_error", f"no fake response for node '{call.node_id}'")
        if isinstance(response, list):
            response = response[min(call.attempt, len(response)) - 1]
        if callable(response) and not isinstance(response, type):
            response = response(call)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, StepResult):
            return response
        return StepResult(response)

    def calls_for(self, node_id: str) -> list[Any]:
        return [c for c in self.calls if c.node_id == node_id]


def FakeModels(responses: dict[str, Response] | None = None, **kw: Any) -> Fake:
    return Fake(responses or {}, **kw)


def FakeConnectors(responses: dict[str, Response] | None = None, **kw: Any) -> Fake:
    return Fake(responses or {}, **kw)


def RecordingEmitter(**kw: Any) -> Fake:
    """Accepts every emit and records it."""
    return Fake({}, default={"delivered": True}, **kw)
