# 0003. Condition expression language

- Status: accepted
- Date: 2026-11-14 (proposed), 2026-11-14 (accepted)
- Issue: [#4](https://github.com/Sarathi-Inc/agent-builder/issues/4)

## Context

A `condition` node branches on validated data. The [technical guide, §6](../architecture/technical-guide-v2.1.md#node-types) requires it to be **deterministic** and to use an **allowlisted expression language**. Data references must be resolvable statically and type-checked at publish time.

The language has to meet these requirements:

- **Safe.** It can't run arbitrary code, do I/O, read the clock, use randomness or access the environment, and every expression must terminate.
- **Deterministic.** The same inputs always produce the same branch, including when the workflow is replayed (phase 2, Temporal).
- **Statically checkable.** Field references and types can be checked against the JSON Schemas of `contract.input` and of the upstream node outputs before publishing.
- **Readable.** People reviewing a spec, and the chat builder generating it (phase 9), can both read and write it reliably.
- **Implementable in Python.** The platform API and spec validation use Python (§20).

## Options

| Option | Safe and terminating | Readable | Static type-checking | Notes |
| --- | --- | --- | --- | --- |
| **CEL subset** | Yes, by design: not Turing-complete, no side effects | Good: `input.amount > 1000` | Specified by the language; we check types against our own schemas | Used for policy and validation rules, for example in Kubernetes and Google Cloud IAM conditions. Has a public specification and conformance tests. |
| JSON Logic | Yes | Poor: `{">": [{"var": "input.amount"}, 1000]}` | Not specified; we would build all of it | JSON-native, trivial to evaluate, but painful to review. |
| Custom grammar | Whatever we build | Whatever we design | We build all of it | Full control, but a new language to document, test and secure. |
| Python expressions (`eval`, or an AST allowlist) | No; hard to sandbox correctly | Good | No | Rejected: a well-known source of sandbox escapes. |
| JMESPath / JSONPath | Mostly | Fair | No | Built for querying, not for boolean logic. Weak typing. |
| Rego (OPA) | Yes | Fair | Partial | A full policy engine. Much more than a branch condition needs. |

## Decision

**`condition` expressions use a restricted subset of [CEL](https://github.com/google/cel-spec) (Common Expression Language).** Anything outside the allowlist below is rejected when the spec is validated.

### Condition node shape

```yaml
- id: route_payment
  type: condition
  cases:
    - when: 'input.amount > 1000 && input.currency == "USD"'
      next: request_approval
    - when: 'has(nodes.lookup_customer.output.risk) && nodes.lookup_customer.output.risk == "high"'
      next: manual_review
  default: auto_process          # required
  on_failure: notify_operator
```

- Cases are evaluated **in order**. The first case whose expression is `true` wins.
- A `default` branch is **required**, so a condition always selects exactly one branch.
- Every `when` expression must type-check to `bool`.
- The trace records which case matched (its index, or `default`). It does not record the evaluated data.

Reference syntax such as `input.<path>` and `nodes.<id>.output.<path>` is defined by ADR 0004. This ADR only requires that those references are valid CEL field selections.

### Allowed in V1

| Category | Allowed |
| --- | --- |
| Literals | `null`, `true`/`false`, integers, doubles, strings, list literals (only on the right-hand side of `in`) |
| Field access | `a.b.c`, and `a[0]` / `a["key"]` with a constant index or key |
| Logic | `!`, `&&`, `\|\|` |
| Comparison | `==`, `!=`, `<`, `<=`, `>`, `>=` |
| Membership | `x in [..]`, `x in some_list` |
| Presence | `has(a.b)` |
| Functions | `size()`, `startsWith()`, `endsWith()`, `contains()` |
| List macros | `all()` and `exists()`, on lists only, not nested |

### Not allowed in V1

| Excluded | Why |
| --- | --- |
| Arithmetic (`+ - * / %`) | Computed values belong in a `transform` node, where they are schema-checked and appear in the trace. This keeps branching auditable, which matters for financial and other high-impact decisions (§6). |
| `matches()` (regex) | Python regex engines can backtrack, so a crafted pattern can hang evaluation (ReDoS). |
| Timestamps, durations and any notion of "now" | Reading the clock is non-deterministic. Time-based decisions use `wait` deadlines, or a value computed upstream. |
| The ternary operator `? :`, `map()`, `filter()`, `exists_one()`, nested comprehensions, and comprehensions over maps | Not needed to pick a branch, and they make the cost and the static checks harder to bound. |
| Custom functions and extension libraries | Each would be a new trust surface. They can be added later by ADR. |
| Type conversions such as `int()`, `string()` and `dyn()` | Types come from schemas. Conversions hide type mismatches that the validator should report. |

### Static checks at publish time

The [semantic validator](https://github.com/Sarathi-Inc/agent-builder/issues/9) parses each expression and checks it against the JSON Schemas in scope:

1. **References resolve** to `input` or to an upstream node visible from this point in the graph, following the scoping rules of ADR 0002 and ADR 0004.
2. **Types map from JSON Schema:** `integer` → int, `number` → double, `string`, `boolean`, `array`, `object`, `null`. **Mixing int and double in a comparison is an error.** Write `amount > 1000.0` when `amount` is a `number`. This avoids differences between CEL implementations in mixed-type numeric comparison.
3. **Optional or nullable fields need a guard.** A field that isn't in `required`, or whose type allows `null`, may only be used after a `has(...)` or `!= null` check joined with `&&` in the same expression. For example, `has(x.risk) && x.risk == "high"`.
4. **`all()` and `exists()`** are only allowed on arrays whose schema declares `maxItems`.
5. **Size limits:** each expression has a maximum length and a maximum syntax-tree depth, set by operational limits. Every syntax-tree node must be on the allowlist.

### Evaluation at run time

- Expressions are evaluated only against the immutable upstream snapshot that the node receives (§6). They can't change any state.
- An evaluation error (should one get past the static checks) is a **non-retryable failure** of the node, and the run takes `on_failure`. It is never treated as `false`.
- No expression is ever passed to a general-purpose evaluator such as `eval`.

### Implementation (informative)

The static checker is ours, because it works against our JSON Schemas. For parsing and evaluating, the implementation issue will compare an existing Python CEL library against a small evaluator of our own for this subset. Either way, the result must pass the relevant cases from the [cel-spec conformance tests](https://github.com/google/cel-spec), plus our own tests for every excluded construct.

## Resolved review questions

1. **No arithmetic in conditions.** Values that need calculating are computed in a `transform` node first. Allowing arithmetic later needs a new ADR.
2. **First-match ordered cases.** Cases are evaluated in order and the first `true` case wins. Cases don't need to be mutually exclusive, and the validator doesn't try to prove that they are. The order is part of the spec and visible in review.
3. **Limits stay in operational settings.** The schema doesn't fix a recommended expression length or depth. Each is required to exist as an operational limit, and the platform may enforce stricter plan limits.

## Consequences

- Specs stay readable, and the chat builder produces a well-known expression syntax instead of an invented one.
- The validator gains a CEL parser and a schema-aware type checker. That is the main implementation cost of this decision.
- Conditions can't compute values. Specs that need arithmetic add a `transform` node first, which makes the computed value visible in traces.
- Anything later added to the allowlist (such as arithmetic, regex or time) needs a new ADR and a schema version bump. Specs written for the V1 subset stay valid.
- Whether `transform` mappings reuse the same CEL subset is a separate decision, left to a later ADR.
