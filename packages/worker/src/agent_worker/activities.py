"""Activities: the only place a Temporal worker touches models, connectors and emit targets.

Each activity runs one attempt of one call. Retries, budgets and journaling stay
in the workflow (the shared interpreter), so a call behaves exactly as it does
in memory. A definitive provider error (`NodeError`) crosses the activity
boundary as an `ApplicationError` of type `NodeError` and is turned back into a
`NodeError` inside the workflow.
"""

from __future__ import annotations

from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from agent_engine import ConnectorCall, EmitCall, ModelCall, NodeError, StepResult
from agent_spec import CanonicalError

NODE_ERROR = "NodeError"


class AgentActivities:
    """Binds executors to activities. Pass any objects with a `run(call) -> StepResult`."""

    def __init__(self, *, models: Any = None, connectors: Any = None, emitter: Any = None) -> None:
        self.models = models
        self.connectors = connectors
        self.emitter = emitter

    @activity.defn(name="agent.model")
    def run_model(self, call: ModelCall) -> StepResult:
        return _run(self.models, call, CanonicalError.MODEL_PROVIDER_ERROR, "model")

    @activity.defn(name="agent.connector")
    def run_connector(self, call: ConnectorCall) -> StepResult:
        return _run(self.connectors, call, CanonicalError.CONNECTOR_ERROR, "connector")

    @activity.defn(name="agent.emit")
    def run_emit(self, call: EmitCall) -> StepResult:
        return _run(self.emitter, call, CanonicalError.INTERNAL_ERROR, "emit")

    def all(self) -> list[Any]:
        return [self.run_model, self.run_connector, self.run_emit]


def _run(executor: Any, call: Any, missing: CanonicalError, kind: str) -> StepResult:
    try:
        if executor is None:
            raise NodeError(missing, f"no {kind} executor configured on this worker")
        return executor.run(call)
    except NodeError as err:
        raise ApplicationError(
            err.message, err.code.value, type=NODE_ERROR, non_retryable=True
        ) from None
