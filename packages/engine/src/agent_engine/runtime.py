"""The runtime interface: everything the graph walk needs from the outside world.

The interpreter (`interpreter.py`) is pure graph semantics. It reads time, makes
tokens, saves checkpoints, calls executors, sleeps and waits for signals only
through a `Runtime`. Two runtimes implement it:

* `InMemoryRuntime` (in `engine.py`): runs executors directly, and suspends a
  run by raising `Suspend`. The next drive replays the journal.
* the Temporal runtime (issue #54): executors become activities, sleeps and
  waits become durable timers and signals, and time and tokens come from
  Temporal's deterministic workflow APIs.
"""

from __future__ import annotations

from typing import Protocol

from .executors import ConnectorCall, EmitCall, ModelCall, StepResult
from .state import ExecutionRecord

type Call = ModelCall | ConnectorCall | EmitCall


class Runtime(Protocol):
    def now(self) -> float:
        """Seconds since the epoch. Must be deterministic under replay."""
        ...

    def new_token(self) -> str:
        """An unguessable token for an approval or wait."""
        ...

    def concurrent(self) -> bool:
        """Whether `parallel` branches and `foreach` items may run at the same time."""
        ...

    def estimate_cost(self, call: Call) -> float:
        """Estimated maximum credits for one call, reserved before it starts (§14)."""
        ...

    def checkpoint(self, record: ExecutionRecord) -> None:
        """Persist the record. A runtime with its own durable history may do nothing."""
        ...

    async def execute(self, call: Call) -> StepResult:
        """Run one attempt of a model, connector or emit call. Raise `NodeError` on failure."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait between retry attempts."""
        ...

    async def wait_for(self, record: ExecutionRecord, instance: str, deadline_at: float) -> bool:
        """Wait until `record.journal[instance]` is no longer `waiting`.

        Return True once it is resolved, or False if `deadline_at` passes first.
        A runtime that can't wait in place raises `Suspend` instead.
        """
        ...
