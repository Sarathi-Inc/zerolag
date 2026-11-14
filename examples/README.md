# Example agent specs

Hand-written specs that show how to use the [agent spec](../packages/agent-spec/). Every file here is checked in CI: the valid examples must pass `agent-spec validate --strict`, and each invalid example must fail with the errors it declares.

```bash
uv run agent-spec validate --strict examples/*.yaml
uv run agent-spec validate examples/invalid/cycle.yaml
```

## Valid examples

| File | What it shows |
| --- | --- |
| [`support-triage.yaml`](support-triage.yaml) | A schema-constrained `model` step, a CEL `condition`, a connector write with a failure path, and reading `nodes.<id>.error` on that path |
| [`invoice-reminders.yaml`](invoice-reminders.yaml) | A bounded `foreach` with a per-item key and budget, and human `approval` bound to the exact payload. An `approvals` rule makes the send impossible without it. |
| [`account-brief.yaml`](account-brief.yaml) | `parallel` branches with `all_success` and `fail_fast` (ADR 0002), reading branch outputs through the parallel node, and a mapping-only `transform` |
| [`order-status-follow-up.yaml`](order-status-follow-up.yaml) | Durable `wait` nodes with deadlines and timeout paths, `emit`, and an optional input guarded with `has()` |

The model and connector names are placeholders. Connector actions will come from the connector catalog (phase 4).

## Invalid examples

Each file in [`invalid/`](invalid/) starts with a comment that says what's wrong, followed by `# expect: <codes>`, the issue codes the validator must report.

| File | Rejected because |
| --- | --- |
| `cycle.yaml` | Two steps loop. Loops must use a bounded `foreach`. |
| `unreachable-node.yaml` | No edge leads to a step |
| `missing-limits.yaml` | Every limit is required |
| `embedded-secret.yaml` | An API key is pasted into a constant |
| `undeclared-action.yaml` | A connector action is neither declared nor permitted |
| `approval-bypassed.yaml` | An action that needs approval runs without one |
| `unguarded-optional.yaml` | A condition reads an optional field without `has()`, and mixes int with double |
| `identity-as-data.yaml` | `tenant_id` is passed as workflow data |
| `reference-into-branch.yaml` | A step inside a `parallel` branch is read from outside it |
