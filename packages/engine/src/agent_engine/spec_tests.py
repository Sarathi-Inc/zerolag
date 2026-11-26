"""Run a spec's own tests on the engine, with mocks: no models, no connectors, no time
(ADR 0013 §1, role 9; #163).

A test (`tests:` in the spec) gives an input, mocks by node ID and what to expect:

* mocks: a model or connector node's answer (an output, or `{"error": code}` to fail
  it); an approval node's decision (`{"decision": "approved" | "rejected"}`); a wait
  node's outcome (`{"timeout": true}`, or `{"signal": name, "payload": {...}}`).
* expect, any of:
  - `path`: the nodes that ran, in order, after `start` (a foreach counts once);
  - `not_called`: connector or emit nodes that must not have run;
  - `called`: `{node: {field: value}}`, what a model, connector or emit node was sent
    (#280). The node must have run, and each time it ran each named field must equal
    the value exactly: a list of recipients with one more in it fails. Fields not named
    aren't checked.
  - `output`: fields the run's output must have, with these values;
  - `status`: how the run ended (`succeeded`, `failed`, ...);
  - `error`: the canonical error code it failed with.

Deterministic: the same spec and tests give the same report, every time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .clock import FakeClock
from .errors import NodeError
from .executors import Fake, StepResult

EXPECTATIONS = frozenset({"path", "not_called", "called", "output", "status", "error"})
_MAX_STEPS = 50  # approvals and waits answered in one test, at most
_ENDED = {
    "succeeded",
    "failed",
    "skipped",
    "approval_approved",
    "approval_rejected",
    "approval_expired",
    "wait_signalled",
    "wait_timed_out",
    "cancelled",
}


@dataclass(frozen=True)
class TestResult:
    test_id: str
    passed: bool
    failures: tuple[str, ...] = ()
    path: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.test_id,
            "passed": self.passed,
            "failures": list(self.failures),
            "path": list(self.path),
        }


@dataclass(frozen=True)
class TestReport:
    results: tuple[TestResult, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(r.passed for r in self.results)

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "results": [r.as_dict() for r in self.results]}


def run_spec_tests(spec: Any, catalog: Any = None) -> TestReport:
    """Every test in `spec.tests`, each on a fresh engine. A spec with no tests fails:
    an agent the builder writes always comes with its tests."""
    if not spec.tests:
        return TestReport((TestResult("(none)", False, ("the spec has no tests",)),))
    return TestReport(tuple(_run_one(spec, test, catalog) for test in spec.tests))


def _answers(mocks: dict[str, Any]) -> dict[str, Any]:
    """Each node's scripted answer. A mocked failure must name a real error code: a test
    that names another fails, saying so, rather than stopping the run (#166)."""
    from .errors import CanonicalError

    codes = {c.value for c in CanonicalError}

    def answer(node: str, mock: Any) -> Any:
        if isinstance(mock, dict) and set(mock) == {"error"}:
            if str(mock["error"]) not in codes:
                raise _Unanswered(
                    f"the mock for {node} fails with {mock['error']!r}, which isn't an error "
                    f"code (use one of: {', '.join(sorted(codes))})"
                )
            return NodeError(str(mock["error"]), "mocked failure")
        return StepResult(mock)

    return {node: answer(node, m) for node, m in mocks.items()}


def _run_one(spec: Any, test: Any, catalog: Any) -> TestResult:
    from .engine import Engine

    unknown = set(test.expect) - EXPECTATIONS
    if unknown:
        return TestResult(test.id, False, (f"unknown expectations: {sorted(unknown)}",))
    clock = FakeClock()
    try:
        answers = _answers(dict(test.mocks))
    except _Unanswered as exc:
        return TestResult(test.id, False, (str(exc),))
    models, connectors, emitter = Fake(answers), Fake(answers), Fake(answers, default={})
    try:
        engine = Engine(
            spec,
            models=models,
            connectors=connectors,
            emitter=emitter,
            clock=clock,
            catalog=catalog,
        )
        run = engine.start(dict(test.input))
        for _ in range(_MAX_STEPS):
            if not run.pending:
                break
            run = _answer_pending(engine, run, run.pending[0], test.mocks, clock)
        else:
            return TestResult(test.id, False, ("the run never finished",))
    except _Unanswered as exc:
        return TestResult(test.id, False, (str(exc),))
    except Exception as exc:  # the engine refused: the spec or the input is wrong
        return TestResult(test.id, False, (f"the run couldn't start: {exc}",))

    path = _path(run.trace)
    failures = []
    expect = test.expect
    if "path" in expect and list(path) != list(expect["path"]):
        failures.append(f"path was {list(path)}, expected {list(expect['path'])}")
    for node in expect.get("not_called", ()):
        if connectors.calls_for(node) or emitter.calls_for(node):
            failures.append(f"{node} was called, and must not be")
    for node, fields in (expect.get("called") or {}).items():
        calls = models.calls_for(node) + connectors.calls_for(node) + emitter.calls_for(node)
        if not calls:
            failures.append(f"{node} wasn't called, and must be")
            continue
        if not isinstance(fields, dict):
            failures.append(f"called.{node} must map its fields to their values")
            continue
        for call in calls:
            sent = _sent(call)
            for key, want in fields.items():
                got = sent.get(key, _MISSING)
                if got != want:
                    shown = "missing" if got is _MISSING else repr(got)
                    failures.append(f"{call.instance} was sent {key} {shown}, expected {want!r}")
    for key, want in (expect.get("output") or {}).items():
        got = (run.output or {}).get(key, _MISSING)
        if got != want:
            shown = "missing" if got is _MISSING else repr(got)
            failures.append(f"output.{key} was {shown}, expected {want!r}")
    if "status" in expect and run.status.value != expect["status"]:
        failures.append(f"the run {run.status.value}, expected {expect['status']}")
    if "error" in expect:
        code = (run.error or {}).get("code")
        if code != expect["error"]:
            failures.append(f"the run's error was {code}, expected {expect['error']}")
    if failures:  # say which steps failed and why: a fix needs the reason (#164)
        for instance, entry in run.journal.items():
            error = entry.get("error") if entry.get("status") == "failed" else None
            if error:
                failures.append(f"the run failed at {instance}: {_reason(instance, error)}")
    return TestResult(test.id, not failures, tuple(failures), path)


class _Unanswered(Exception):
    pass


def _sent(call: Any) -> dict[str, Any]:
    """What a step was sent: a model's or connector's input, an emit's payload."""
    sent = getattr(call, "input", None)
    if sent is None:
        sent = getattr(call, "payload", None)
    return dict(sent or {})


_MISSING = object()


def _answer_pending(engine: Any, run: Any, pending: dict[str, Any], mocks: Any, clock: Any):
    node = pending["node_id"]
    mock = mocks.get(node)
    if mock is None:
        raise _Unanswered(f"the run waits at {node}, and the test doesn't say what happens")
    if pending["kind"] == "approval":
        return engine.approve(
            run.execution_id,
            pending["instance"],
            token=pending["token"],
            decision=str(mock.get("decision", "approved")),
            approver=str(mock.get("approver", "test")),
            role=(pending.get("approver_roles") or ["test"])[0],
            payload_hash=pending["payload_hash"],
        )
    if mock.get("timeout"):
        clock.advance(max(0.0, pending["deadline_at"] - clock.now()) + 1)
        return engine.resume(run.execution_id)
    return engine.signal(
        run.execution_id,
        pending["instance"],
        token=pending["token"],
        signal=str(mock.get("signal", pending.get("signal", ""))),
        payload=mock.get("payload"),
    )


def _reason(instance: str, error: dict[str, Any]) -> str:
    """A failed step's reason, said so the test's author can act on it."""
    message = str(error.get("message") or "")
    if message.startswith("no fake response for node"):
        node = instance.split("[", 1)[0].split("/")[-1]
        return f"the test has no mock for {node}: every step the run reaches needs one"
    return message


def _path(trace: list[dict[str, Any]]) -> tuple[str, ...]:
    """The top-level nodes that ran, in order: `drafts[inv_1]/draft` counts as `drafts`."""
    path = ["start"]
    for event in trace:
        instance = event.get("instance") or ""
        if not instance or event.get("event") not in _ENDED | {"started", "awaiting_approval"}:
            continue
        node = instance.split("[", 1)[0].split("/", 1)[0]
        if node != path[-1]:
            path.append(node)
    return tuple(path)
