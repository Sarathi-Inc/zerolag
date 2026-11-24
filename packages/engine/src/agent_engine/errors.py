"""Errors raised by executors and by the engine API."""

from __future__ import annotations

from agent_spec import CanonicalError


class NodeError(Exception):
    """A definitive failure reported by an executor (model, connector, emit).

    Raise this from an executor when the provider answered with an error. Any
    *other* exception is treated as a crash of the worker: the run stops and can
    be resumed from its last checkpoint.
    """

    def __init__(
        self, code: CanonicalError | str, message: str = "", *, retry_after: float | None = None
    ) -> None:
        self.code = CanonicalError(code)
        self.message = message or self.code.value
        # The provider's Retry-After, in seconds: a retry waits at least this long.
        self.retry_after = retry_after
        super().__init__(f"{self.code.value}: {self.message}")


class EngineError(Exception):
    """Base class for errors from the engine API."""


class SpecNotValid(EngineError):
    """The spec failed validation; the engine refuses to run it."""


class ConnectionRequired(EngineError):
    """A connector the spec uses has no usable connection bound in the run's context."""


class InputNotValid(EngineError):
    """The run input does not match `contract.input`."""


class ExecutionNotFound(EngineError):
    pass


class WorkerUnavailable(EngineError):
    """No worker answered a question about a run in time (#230): its run workers are all
    stopped or busy. The run itself is fine; ask again shortly."""


class SignalRejected(EngineError):
    """A signal or approval was refused: unknown, stale, duplicate, expired or mismatched."""


class AuthorizationLapsed(EngineError):
    """The run's authorisation expired, and the recheck refused to renew it (ADR 0012
    §5, #26): the caller left the tenant, its key was revoked, or a connection is no
    longer active. The run stops before its next connector call."""
