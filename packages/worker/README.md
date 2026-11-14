# agent-worker

Runs agent specs as durable **Temporal** workflows: phase 2, [issue #54](https://github.com/Sarathi-Inc/agent-builder/issues/54), [ADR 0005](../../docs/adr/0005-temporal-deployment.md).

The workflow is the same `Interpreter` the in-memory engine uses (`packages/engine`), on a `TemporalRuntime`. Specs therefore behave identically in memory and on Temporal, and a parity test checks that.

## Try it

With the local stack running ([`deploy/compose`](../../deploy/compose/)):

```bash
uv run agent-worker demo
```

This runs the four example agents (including an approval and a signal) with scripted fake executors, and prints a link to each run in the Temporal UI at <http://127.0.0.1:8080>.

## Use it

```python
from temporalio.client import Client
from agent_spec import load_spec
from agent_worker import TemporalEngine, build_worker

client = await Client.connect("127.0.0.1:7233", namespace="dev")
async with build_worker(client, models=my_models, connectors=my_connectors):
    engine = TemporalEngine(client, load_spec("examples/invoice-reminders.yaml"))
    run = await engine.start({"customer_id": "c_1"}, idempotency_key="req-42")
    # run.status == waiting; run.pending[0] holds the approval's token and payload hash
    run = await engine.approve(
        run.execution_id,
        "approve",
        token=...,
        decision="approved",
        approver="u_1",
        role="finance_manager",
        payload_hash=...,
    )
```

`TemporalEngine` has the same interface as the in-memory `Engine` (`start`, `get`, `approve`, `signal`, `cancel`, `reconcile`), but its methods are async.

## How runs map onto Temporal

| Agent run | Temporal |
| --- | --- |
| Execution ID | Workflow ID. An idempotency key gives a stable ID, so a duplicate admission joins the existing run (#14). |
| Model, connector and emit calls | Activities `agent.model`, `agent.connector` and `agent.emit`, with one Temporal attempt each. Retries follow the spec's `retry_policy` and are journaled by the interpreter, with backoff on durable timers. |
| Approvals and signals | Workflow Updates. Validators apply the shared rules (`agent_engine.signals`) to a copy of the record, so bad tokens, roles, hashes and late decisions are rejected without changing the run. |
| Wait deadlines, approval expiry | Durable timers |
| A side-effecting call with an unknown outcome (activity timeout or worker crash) | The run moves to `needs_reconciliation`, and the call is not retried (§10, #15). The `reconcile` update settles it. |
| Cancel | Temporal workflow cancellation; the record shows `cancelled` |
| Status | The `record` query |

## Tests

`uv run pytest packages/worker` runs on the Temporal SDK's **time-skipping test server**, with no Docker needed; it is downloaded on first use. Test workers run with no workflow cache (`max_cached_workflows=0`), so every workflow task replays the full history, and the suite doubles as a determinism check. They cover:

- the four example specs end to end, plus parity with the in-memory engine;
- approval validation (token, role, payload hash, decision, duplicates);
- approval expiry and wait timeouts on durable timers (days, skipped instantly);
- retries with backoff, and non-retryable errors;
- idempotent admission, survival across a worker restart (#13, #17), reconciliation of an unknown side effect (#15), cancellation, and node timeouts.

## Not yet

- Branches and foreach items still run one at a time (#59).
- Large payloads are still kept in history (#55), and payloads are not yet encrypted (#57).
- There are no recorded-history replay tests in CI yet (#58).
- There are no real model or connector executors yet: phases 4 and 7.
