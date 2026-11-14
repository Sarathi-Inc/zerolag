# 0002. Parallel join representation

- Status: accepted
- Date: 2026-11-14 (proposed), 2026-11-14 (accepted)
- Issue: [#3](https://github.com/Sarathi-Inc/agent-builder/issues/3)

## Context

The [technical guide, §6](../architecture/technical-guide-v2.1.md#dataflow-and-control-rules) requires V1 to choose one way to represent where parallel branches join, and to use it consistently:

- a dedicated `join` node, or
- an explicit join contract on the `parallel` node.

The guide also fixes these rules, which either option must respect:

- Join policies are `all_success`, `any_success` and `best_effort`. `fail_fast` is a failure policy that cancels outstanding branches.
- Workflows are acyclic. Data references are resolved and type-checked statically at publish time.
- Outputs are node-scoped, and every branch receives the same immutable upstream snapshot.
- Concurrency is explicitly limited, and parallel branches compete for the same execution budget.
- Cancellation reaches child branches where supported. Completed external side effects are not undone.

Whichever we choose decides how the spec schema, the semantic validator, the in-memory engine (phase 1) and the Temporal mapping (phase 2) handle concurrency.

## Options

### A. Dedicated `join` node

`parallel` fans out to several successor nodes. A separate `join` node, which has several incoming edges, waits for the branches and applies the join policy.

- **For:** Every edge in the graph is visible, and it maps easily onto a future visual editor.
- **Against:**
  - The validator has to pair each `join` with its `parallel`, and prove that every path from the fan-out reaches exactly that join. Branches that skip the join, or a join that collects branches from two different `parallel` nodes, must be detected and rejected.
  - The set of branches a join waits for is implicit (its incoming edges), so the join policy and the cancellation scope are defined away from the node that starts the concurrency.
  - It adds a twelfth node type.
  - It invites general many-to-one merges in the main graph, which make scoping, cancellation and budgeting harder to reason about.

### B. Join contract on `parallel` (structured branches)

`parallel` owns its branches as nested sub-graphs. It declares the join policy, failure policy and concurrency limit itself. The node completes, and takes its success or failure edge, once the join is resolved. This mirrors how `foreach` already owns its per-item body.

- **For:**
  - The concurrency scope is explicit. Start, branches, join, cancellation and budget all live on one node.
  - There's nothing to pair up. Every branch ends at its parallel node by construction.
  - Branch scoping (no references between sibling branches) is a simple tree check.
  - It maps directly onto a Temporal cancellation scope with deterministic join logic in workflow code.
  - It's consistent with `foreach`, and needs no extra node type.
- **Against:**
  - The spec nests sub-graphs, so the schema and validator have to recurse.
  - It can't express an unstructured join of branches that started from different places. We consider that a feature for V1.

## Decision

**We choose option B: an explicit join contract on `parallel`.** V1 has no `join` node type.

### Shape

```yaml
- id: enrich
  type: parallel
  max_concurrency: 3              # must be <= limits.max_parallel_nodes
  join: all_success               # all_success | any_success | best_effort
  failure_policy: fail_fast       # fail_fast | wait_all
  timeout_seconds: 120            # covers the whole parallel node
  branches:
    - id: crm
      entry: lookup_crm
      nodes: [ ... ]              # an ordinary node list, scoped to this branch
      output: nodes.lookup_crm.output
    - id: billing
      entry: lookup_invoices
      nodes: [ ... ]
      output: nodes.summarise_invoices.output
  on_success: decide
  on_failure: notify_operator
```

The exact reference syntax (`nodes.<id>.output`) is settled in ADR 0004. This ADR fixes the structure and the semantics.

### Branch rules

1. A branch has one `entry` node and an ordinary node list. A branch is complete when it reaches a node with no outgoing success edge. A branch can't contain `start` or `end` nodes.
2. Nodes inside a branch may reference upstream outputs (the shared, immutable snapshot) and nodes in the same branch. **References to sibling branches are rejected** at publish time.
3. A branch's `output` is one declared reference. Its type becomes that branch's entry in the parallel node's output schema.
4. Node IDs are unique across the whole workflow, including nested branches, so traces and checkpoints stay unambiguous.
5. `parallel` and `foreach` may nest inside a branch, up to a maximum nesting depth set in operational limits.
6. A spec needs at least two branches. A parallel node with one branch is rejected as pointless.

### Join policies

| `join` | Succeeds when | Fails when | Output |
| --- | --- | --- | --- |
| `all_success` | Every branch succeeds | Any branch fails, times out or is cancelled | `{ branches: { <branch_id>: <output> } }` |
| `any_success` | The first branch succeeds; the rest are cancelled | Every branch has failed | `{ winner: <branch_id>, output: <output> }` |
| `best_effort` | Every branch reaches a terminal state | Never fails because a branch failed, only on a node-level timeout or cancellation | `{ branches: { <branch_id>: { status, output?, error? } } }` |

Under `any_success`, "first" is the first success recorded by the orchestrator. That order is part of the durable history, so replay produces the same winner.

### Failure policies

| `failure_policy` | Behaviour | Valid with |
| --- | --- | --- |
| `fail_fast` | When a branch failure makes the join impossible, cancel the outstanding branches and take `on_failure` | `all_success` only |
| `wait_all` | Let every branch reach a terminal state, then evaluate the join | All policies (and the only option for `any_success` and `best_effort`) |

Any other combination is a semantic validation error.

### Fan-in in the main graph

Without a `join` node, the only way to join concurrent work is the `parallel` node. A node in the main graph may still have several predecessors, but **only when those predecessors are mutually exclusive**. Examples are the branches of a `condition` node, or a success edge and a failure edge that meet. The semantic validator proves this, and rejects any fan-in it can't show to be exclusive.

### Budget, cancellation and side effects

- Branches run at most `max_concurrency` at a time, against the same execution budget. Every billable operation in a branch makes its own atomic reservation (§14), so branches can't spend the same remaining balance twice.
- Cancelling the parallel node (through `fail_fast`, an `any_success` win, a timeout or a run cancellation) propagates to every outstanding branch, including nested ones.
- Side effects a cancelled branch has already completed are **not** undone. Connector writes stay in the operation journal in whatever state they reached (§10).
- The engine checkpoints when the node starts, when each branch finishes and when the join is resolved.

### Temporal mapping (phase 2, informative)

Each branch runs inside one cancellation scope that belongs to the parallel node. Branch nodes stay as activities. The join is evaluated in deterministic workflow code, using completion events from history. Branches may become child workflows later if history size requires it. That's an implementation detail, invisible in the spec.

## Resolved review questions

1. **No `min_successes` setting on `best_effort`.** `best_effort` never fails because a branch failed. Downstream nodes read each branch's `status`. If a validated use case needs a threshold, it can be added later as an optional field without breaking existing specs.
2. **Losing branches are cancelled under `any_success`.** Once a winner is recorded, outstanding branches are cancelled. Side effects they already completed stay in place, and their connector writes stay in the operation journal.
3. **Maximum nesting depth is an operational limit.** The schema doesn't hard-code a number. The depth is set in the spec's operational limits, and the platform may enforce a stricter plan limit.

## Consequences

- The spec schema has a recursive `Branch` model. The validator walks nested scopes for reachability, cycle checks, reference resolution and ID uniqueness.
- The semantic validator gains three checks: rejecting references to sibling branches, rejecting invalid `join` and `failure_policy` combinations, and proving that fan-in in the main graph is mutually exclusive.
- The parallel node's output schema is derived from its branch outputs and the join policy, so downstream references are type-checked like any other node's.
- A future visual editor renders `parallel` as a container, the same way as `foreach`, rather than as free-form edges.
- Unstructured joins are deliberately not expressible. If a validated use case needs one, a new ADR can introduce a `join` node in a later schema version without breaking existing specs.
- §6 of the technical guide now records this choice and links to this ADR.
