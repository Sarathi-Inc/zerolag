# 0011. The model proxy and the usage ledger

- Status: accepted
- Date: 2026-11-20
- Issue: [#124](https://github.com/Sarathi-Inc/agent-builder/issues/124)

## Context

Every model step in a run still calls a test fake (`FakeModels`): agents can't think yet. The technical guide (§14, §19, §20) asks for:
- **one route to model providers**, which:
  - holds the provider credentials;
  - enforces an allow-list of exact model IDs;
  - applies budgets and coordinated rate limits;
  - normalises usage, costs and errors;
  - fails over only where the spec allows;
- **credits**, with a versioned rate card and an **append-only ledger**. An atomic reservation is made before each billable operation, then settled; duplicate usage events are ignored; uncertain charges stay pending, never zero;
- **who pays**: the agent's owner by default, resolved before the run and recorded;
- the acceptance criteria behind these:
  - #20: parallel branches cannot overspend the execution budget;
  - #29–#34: billing correctness.

The guide's technology table already chose **"a custom provider adapter service"** for the proxy. The project's rule is open-source, self-hosted components only.

### What exists

- **Specs pin models exactly.** `ModelConfig` names a provider and a `model_id`, plus the only fallbacks allowed. A model node has its `instructions`, an `output_schema` and `max_output_tokens`.
- **Each call is an activity.** A model call becomes a `ModelCall` activity, one attempt each; the interpreter retries and journals.
- **The engine already holds budget per call.** Before each call, the interpreter holds that call's estimated maximum cost and tokens against the run's limits, and its `foreach` budgets. The check and the hold are atomic in the workflow, so concurrent branches can't spend the same balance. But `TemporalRuntime.estimate_cost` returns 0 today: nothing gives it an estimate.
- **Ollama (MIT)** already runs in the local stack, for embeddings.

### Facts checked on 2026-11-20

- **Structured output:**
  - **Ollama** honours an OpenAI-style `response_format: {type: json_schema}` on its OpenAI-compatible endpoint (`/v1/chat/completions`), and returns `usage` in the OpenAI shape. Checked locally: Ollama 0.40.15 with `qwen2.5:0.5b` (Apache-2.0) returned schema-valid JSON, with `usage.prompt_tokens` and `usage.completion_tokens`.
  - **vLLM** (Apache-2.0) supports structured outputs on its OpenAI-compatible server by default, with xgrammar or guidance.
  - **llama.cpp's server** (MIT) takes a JSON schema too.
- **LiteLLM** is open-core: MIT, except an `enterprise/` directory under a commercial licence, which gates SSO, audit logs, team management and several guardrails. Its budgets and spend tracking don't match the ledger semantics we need: reservations before each operation, idempotent events, and pending reconciliation.

## Decision

### 1. A model proxy service of our own

`packages/model-proxy` is a small internal HTTP service. It is the only component that talks to model providers.

- **Who can call it.** The worker's model activity calls it with a service token, plus the call's trusted context: tenant, principal, agent version, execution, node, attempt and operation ID. Agents never reach it directly.
- **One request is one model call.** The request carries the call's model, instructions, input, output schema and `max_output_tokens`. The response is the parsed output, with normalised usage and a provider event ID.
- **Provider credentials** live in OpenBao, read by the proxy only. Self-hosted servers may need none; they never reach packages, sandboxes or the worker.
- **The allow-list** is the deployment's catalog of providers and exact model IDs (`models.yaml`: provider, model ID, context window, rate card entry, limits). It is checked at publish and again on every call. An unknown model is refused before anything is sent.
- **Fallbacks** happen only to the targets the spec lists, and only after errors that are safe to retry. Every attempt is recorded.

### 2. Adapters: OpenAI-compatible first, self-hosted by default

One adapter speaks the **OpenAI-compatible chat completions API**. It covers Ollama, vLLM, llama.cpp's server, SGLang and LocalAI.
- **Structured output:** `response_format` with the node's JSON Schema. The proxy validates the answer against the schema; the engine checks it again.
- **Usage:** read from `usage`. If a server omits it, the event is marked `estimated`, with a conservative token count.
- **Errors normalised:**
  - `rate_limited` for a 429, with Retry-After;
  - `model_provider_error` for a 5xx or a malformed answer;
  - `execution_timed_out`, which is **an unknown charge**, not zero;
  - `invalid_input` for a context overflow.
- **Cancellation:** a cancelled activity aborts the request, and the charge is pending.

Hosted providers (Anthropic, OpenAI and others) would be further adapters behind the same interface. They're **off by default**, and not part of V1, under the self-hosted rule. A deployment that wants one adds it explicitly.

The local stack serves a small open-weights model through Ollama. CI runs a tiny one through llama.cpp's server, so a real model answers on every pull request.
- *As built in #125:* CI runs **Ollama, like the local stack**, with Qwen2.5 0.5B Instruct (Apache-2.0, about 400 MB, cached between runs). There were two reasons. No well-licensed model of about 100 MB was published as a GGUF. And one server in both places is one less thing to differ.

### 3. Estimates in the run, deterministically

- **A versioned rate card**, `rates.yaml`, maps each model to credits per thousand input and output tokens. Self-hosted models are priced by the operator, at whatever they choose to charge for compute.
- **Admission pins the run's rate card version** in its trusted context, so the run's estimates are deterministic and replay the same.
- **`TemporalRuntime.estimate_cost(call)`** becomes `rate.input × ⌈input bytes / 3⌉ + rate.output × max_output_tokens`. Dividing bytes by 3 overestimates tokens on purpose.
- **The engine's existing per-call holds** then work as designed: parallel branches and `foreach` items compete for the same limit (acceptance #20).

### 4. The ledger, in the platform database

These are new tables, under the same tenant row-level security as the rest (ADR 0007):
- **`credit_accounts`:** a balance per payer (a tenant's account in V1).
- **`ledger_entries`**, append-only: grants, usage, adjustments and settlements. Corrections are new entries, never edits.
- **`reservations`:** one per billable operation, with these fields:
  - `operation_id` (unique);
  - account, amount, status (`held`, `settled`, `released` or `pending`);
  - execution, node, attempt and agent version.
- **`usage_events`:** unique by provider event ID, or our operation ID.

**The operation cycle**, in the proxy:
1. **Reserve** the call's maximum cost, atomically, in one statement: insert the reservation only if `balance − held − pending` covers it. Concurrent reservations can't overdraw the account (#29). Otherwise refuse with `budget_exceeded`, before anything is sent.
2. **Call** the provider.
3. **Settle**: record the usage event (a duplicate delivery is a no-op, #30), charge the actual cost, and release the rest (#31).
4. **On an unknown outcome** (a timeout, a dropped connection, a cancellation), mark the reservation `pending` at its full amount (#32). It's held until reconciled: from the provider's usage if one exists, otherwise by an operator, or at the full amount after a set window. It's never zero.

**Every entry carries** tenant, payer, agent version, execution, node, operation and provider event (#33).

*As built in #127:* the hold-call-settle cycle runs in the **worker's activity**, not in the proxy. The activity already holds the database connection and the operation journal, and the proxy stays stateless: it only holds provider credentials. The proxy reports, for every failure, whether the provider may have charged (`charged`: no, yes or unknown). The activity then releases, settles or keeps the hold pending to match. Each call carries its pinned prices and maximum cost (`billing`), from the run's rate card, never from data.

**In-flight exposure is bounded by the reservations themselves.** A call can't start without holding its maximum. So after a hard limit or a cancellation, the most that can still be charged is what's already held (#34). It's documented and shown.

### 5. Who pays

**The owner pays in V1.** Admission resolves the payer from trusted context only: the tenant's account. It records the payer on the run, and nothing in the input can change it. Caller-pays comes with the gateway (phase 6), on the same model. Plan limits can only tighten a spec's limits, never loosen them.

### 6. Limits across workers

These are kept in Postgres, which the platform already runs; no Redis. Each limit is a row with leases:
- **per-provider concurrency and rate**, as a token bucket refilled on read;
- **per-tenant daily and monthly budgets**.

Every proxy instance checks them in the same transaction as the reservation.

## Consequences

- **Agents can run on real models,** self-hosted and open-weights by default, with no provider key outside the proxy.
- **Spending is bounded before it happens:**
  - within a run, by the engine's holds with real estimates;
  - across runs, by the ledger's atomic reservations;
  - and the bounded in-flight exposure is stated.
- **More to run:** the proxy is one more service on the platform's own database. Its correctness rests on the reservation statement and the event uniqueness constraint, so those get concurrent and duplicate-delivery tests.
- **Estimates are conservative**, so a run may stop on budget before its true spend reaches the limit. Pinning the rate card per run keeps estimates stable, and settlement records the real cost.
- **Hosted providers are a deliberate later step,** an adapter away, not a default.

## Resolved review questions

Accepted by the maintainer on 2026-11-20, with the proposed answers:

1. **The proxy:** our own service, as the guide chose. *Alternative:* LiteLLM. It is open-core, its spend tracking doesn't match the ledger, and it would still need our reservation layer.
2. **V1 providers:** OpenAI-compatible self-hosted servers only, with hosted adapters later and opt-in. *Alternative:* ship an Anthropic or OpenAI adapter in V1, off by default.
3. **Estimating input tokens:** bytes ÷ 3 (conservative, with no tokenizer dependency). *Alternative:* the server's `/tokenize` endpoint where one exists (vLLM, llama.cpp), which is tighter but an extra round trip.
4. **Unreconciled pending charges:** settle at the full reserved amount after 24 hours unless reconciled. *Alternative:* keep them pending until an operator decides.
5. **The CI model:** a tiny open-weights model, about 100 MB, on llama.cpp's server, so every pull request calls a real model. *Alternative:* real-model tests nightly only.

## Implementation

| Issue | Scope |
| --- | --- |
| [#125](https://github.com/Sarathi-Inc/agent-builder/issues/125) The model proxy | The service, the OpenAI-compatible adapter, structured output, errors, allow-list, credentials, fallbacks; the worker's model executor calls it; a real model in the local stack and CI |
| [#126](https://github.com/Sarathi-Inc/agent-builder/issues/126) The ledger | Accounts, entries, reservations, usage events, under RLS; atomic reservation; idempotent settlement; adjustments (#29, #30, #31, #33) |
| [#127](https://github.com/Sarathi-Inc/agent-builder/issues/127) Estimates and holds | The rate card, pinned per run; `estimate_cost`; per-operation reservations wired into model and connector calls (#20, #34) |
| [#128](https://github.com/Sarathi-Inc/agent-builder/issues/128) Uncertain charges | Pending reservations, reconciliation, the settlement window, the disclosed in-flight exposure (#32) |
| [#129](https://github.com/Sarathi-Inc/agent-builder/issues/129) Limits across workers | Provider rate and concurrency, tenant daily and monthly budgets, in Postgres |
