# agent-engine

A deterministic, in-memory engine that runs a validated agent spec. This is **phase 1** of the [build order](../../docs/architecture/technical-guide-v2.1.md#18-build-order), covering [issue #12](https://github.com/Sarathi-Inc/agent-builder/issues/12). Phase 2 runs the same model on Temporal.

```python
from agent_spec import load_spec
from agent_engine import Engine, FakeClock, FakeConnectors, FakeModels

engine = Engine(
    load_spec("examples/support-triage.yaml"),
    models=FakeModels({"classify": {"category": "billing", "urgent": True}}),
    connectors=FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
    clock=FakeClock(),
)
run = engine.start({"message": "I was charged twice", "customer_email": "a@example.com"})
run.status  # RunStatus.SUCCEEDED
run.output  # {"category": "billing", "ticket_filed": True}
```

## Structure

| Module | Role |
| --- | --- |
| `interpreter.py` | The graph walk: node semantics, joins, foreach, conditions, approvals, waits, budgets, retries. It doesn't know where it runs. |
| `runtime.py` | The `Runtime` interface: everything the walk needs from outside (time, tokens, checkpoints, executor calls, sleep, waiting for a signal) |
| `engine.py` | `Engine` (the public interface) and `InMemoryRuntime` |
| `signals.py` | The rules for approvals, signals, cancellation and reconciliation, shared by every runtime |

The Temporal worker (#54) is a second `Runtime`. Executor calls become activities, `sleep` and `wait_for` become durable timers and signals, and time and tokens come from Temporal's deterministic APIs. `tests/test_runtime.py` already runs the interpreter on a runtime that waits in place, the way Temporal will.

## How it works

- **Replay from a journal.** Every node *instance* writes its result to the run's journal, and the run is checkpointed after each node. Resuming walks the graph again from `start`, and journaled nodes return their recorded result without running. After a pause, a signal or a crash, work continues exactly where it stopped. This is the same replay model Temporal uses (§9).
- **Instance keys** name a node in context: `send`, `gather/crm/get_account` (a parallel branch), or `drafts[inv_42]/draft` (a foreach item, keyed by its `item_key`).
- **Executors** run model, connector and emit steps behind small interfaces (`ModelExecutor`, `ConnectorExecutor`, `EmitExecutor`). `FakeModels`, `FakeConnectors` and `RecordingEmitter` script responses per node: a value, a list (one per attempt), an exception, or a function.
- **In memory, branches and items run one at a time,** in declared order. On Temporal they run concurrently (#59). The join and failure-policy semantics are the same either way (ADR 0002).
- **Budget reservations:** before every billable call, the interpreter holds that call's maximum (its estimated credits, `max_output_tokens`, and one connector call). Concurrent work can't spend the same remaining balance (§14).

## Public interface

| Method | Purpose |
| --- | --- |
| `start(input, idempotency_key=None)` | Validate the input against `contract.input` and run. A repeated idempotency key returns the existing run instead of creating a second one. |
| `get(execution_id)` | Load the current record |
| `resume(execution_id)` | Continue from the last checkpoint, after a crash or to process expired waits |
| `approve(execution_id, instance, token=, decision=, approver=, role=, payload_hash=)` | Decide a pending approval |
| `signal(execution_id, instance, token=, signal=, payload=)` | Deliver a signal to a pending wait |
| `cancel(execution_id)` | Cancel a run |
| `reconcile(execution_id, instance, succeeded=, output=)` | Settle a side effect whose outcome is unknown |

## Guarantees and outcomes

| Situation | What happens |
| --- | --- |
| A worker crashes mid-run (any non-`NodeError` exception) | The run stays `running` at its last checkpoint. `resume()` continues without repeating completed nodes. |
| A crash happens *during* a side-effecting call | The journal shows `dispatched` with no result. On resume the run becomes `needs_reconciliation` and the call is **not** repeated (§10). An operator settles it with `reconcile()`. |
| An executor raises `NodeError` with a retryable code | The engine retries with exponential backoff and seeded jitter, up to the node's `retry_policy.max_attempts` |
| Failure | Node errors carry `reason`: `non_retryable`, `retry_exhausted`, `timeout` or `cancelled` |
| `approval` | Suspends with a random token and the payload's SHA-256. `approve()` must present the token, an allowed role and the same hash, before expiry. If the payload differs on replay, the approval no longer counts. |
| `wait` | Suspends with a token and an absolute deadline. A signal must match the name and token. After the deadline, the next `resume()` takes `on_timeout`. |
| Stale, duplicate or mismatched signals | Raise `SignalRejected`, and the run is unchanged |
| Budgets | Before each billable call, the engine checks run limits (`max_cost_credits`, `max_model_tokens`, `max_connector_calls`) and every enclosing `foreach` budget |
| Run deadline | `limits.max_duration_seconds` is absolute. Passing it fails the run with reason `timeout`. |

## Not yet

- Timeouts are checked after a call returns, using the injected clock. Real preemption comes with Temporal activities.
- Usage from failed attempts before a crash is not recovered. The real ledger (phase 7) records usage events as they happen.
