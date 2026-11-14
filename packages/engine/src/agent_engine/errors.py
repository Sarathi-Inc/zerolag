"""Errors raised by executors and by the engine API."""

from __future__ import annotations

from agent_spec import CanonicalError


class NodeError(Exception):
    """A definitive failure reported by an executor (model, connector, emit).

    Raise this from an executor when the provider answered with an error. Any
    *other* exception is treated as a crash of the worker: the run stops and can
    be resumed from its last checkpoint.
    """

    def __init__(self, code: CanonicalError | str, message: str = "") -> None:
        self.code = CanonicalError(code)
        self.message = message or self.code.value
        super().__init__(f"{self.code.value}: {self.message}")


class EngineError(Exception):
    """Base class for errors from the engine API."""


class SpecNotValid(EngineError):
    """The spec failed validation; the engine refuses to run it."""


class InputNotValid(EngineError):
    """The run input does not match `contract.input`."""


class ExecutionNotFound(EngineError):
    pass


class SignalRejected(EngineError):
    """A signal or approval was refused: unknown, stale, duplicate, expired or mismatched."""
