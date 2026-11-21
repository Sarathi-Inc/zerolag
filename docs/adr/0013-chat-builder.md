# 0013. The chat builder

- Status: proposed
- Date: 2026-11-21
- Issue: [#160](https://github.com/Sarathi-Inc/agent-builder/issues/160)

## Context

Phases 1–8 and 10 are done: every V1 acceptance criterion is closed. Agents run safely and reliably from hand-written specs, which is the guide's gate for the builder (§18). Writing a spec by hand is still the only way to make an agent.

The technical guide asks for (§7):
- **a builder that turns chat into a valid, tested spec.** It runs only at build time, as **nine small roles, not one unconstrained prompt**;
- **a repair loop with a configured limit.** On repeated failure it shows the failing requirement and asks the user. It **never quietly weakens permissions or tests** to make a spec pass;
- **metering:** builder runs have their own budget and rate limits;
- **skills** loaded by trusted platform rules, never picked freely by the model;
- **documents, connector data and user content are data, never trusted instructions;**
- **the builder writes a spec, not code** (§1). The spec is tested, then packaged. A published agent runs without the builder.

What exists to build on:
- the spec, its strict validator and the connector catalog;
- the engine's spec tests, with mocks (`tests:` in a spec);
- publishing, packages and releases (the gateway);
- the model proxy (any OpenAI-compatible provider) and the ledger;
- Keycloak sign-in, and the REST API for runs and approvals.

The user's decisions (2026-11-21):
- **open models by default**, with **frontier models only as an optional provider** a deployment turns on;
- **an evaluation decides the default model.** Qwen2.5 14B is the starting point.

### Facts checked on 2026-11-21

- **Qwen2.5-14B-Instruct and Qwen2.5-32B-Instruct** are Apache-2.0 (their model cards). In Ollama, `qwen2.5:14b-instruct-q4_K_M` is 9.0 GB and `qwen2.5:32b-instruct-q4_K_M` is 20 GB. The reference laptop has 36 GB, so 14B runs alongside the stack, and 32B fits with less room.
- **The guide's diagram of the nine roles** isn't in the repository. The roles below are this ADR's proposal (review question 1).

## Decision

### 1. Nine roles: seven write, two check

Each role has one job, its own instructions and a JSON Schema for its answer, which the model proxy enforces as structured output. Each sees only what its job needs. Two roles aren't models at all, so a weak model can't talk its way past them.

| # | Role | Kind | Does | Produces |
| --- | --- | --- | --- | --- |
| 1 | **Intake** | model | Turns the conversation into requirements: the goal, inputs, outputs, examples, and what must never happen. Asks clarifying questions when something needed is missing | Requirements, or questions for the user |
| 2 | **Connector picker** | model, catalog only | Chooses connectors and actions **from the deployment's catalog**, never inventing one | Connectors and actions, with reasons |
| 3 | **Planner** | model | Lays out the workflow: steps, conditions, approvals before side effects, error paths | A workflow outline |
| 4 | **Spec writer** | model | Writes the spec from the outline, with the spec skills the platform loads | A draft spec |
| 5 | **Prompt writer** | model | Writes each model step's instructions and output schema | Instructions and schemas |
| 6 | **Permission reviewer** | model | Checks least privilege (actions, scopes, side effects, approvals) and explains each grant in plain words | Findings, and an explanation for the user |
| 7 | **Validator** | **deterministic** | The strict validator against the catalog, the same one publishing uses | Pass, or the failing requirements |
| 8 | **Test writer** | model | Writes the spec's tests from the requirements and examples: the paths, the refusals, the side effects that must not happen | Spec tests |
| 9 | **Test runner** | **deterministic** | Runs the spec's tests on the engine, with mocks: no models, no connectors | Pass, or the failing tests |

### 2. The repair loop, and what it may never do

- **Failures go back to the role that can fix them,** with the exact failing requirement: validation to the spec writer, a test to the spec writer or the test writer, a permission finding to the planner. It stops after a configured number of attempts (default 3). Then the builder shows the user the failing requirement and asks.
- **No weakening, enforced in code, not by instructions.** A **guard** compares each repaired draft with the one before. A repair is refused if it:
  - **grants a connector action, scope or side effect the requirements didn't ask for;**
  - **removes an approval;**
  - **deletes a test, or loosens one** (fewer expected paths, a dropped `not_called`).

  Only the user can widen a draft: in the chat, then confirmed in the permission review.

### 3. A session is durable, and every model call is metered

- **A builder session is a Temporal workflow.** Each user turn is an update. Its state (the conversation, the requirements, the current draft, its validation and test results) survives restarts.
- **Every role's call goes through the model proxy and the ledger,** like a run's, and is charged to the tenant's builder budget. Callers' rate limits apply (#140).
- **User content is data.** The conversation, uploaded examples and connector descriptions reach roles as data in the input, never as instructions. Skills load from the platform's reviewed set, never because a model asks for them.
- **A draft is never published by the builder.** The user publishes it through the existing publishing, with its strict validation, pricing, signing and releases. A published agent has no dependency on the builder.

### 4. The model: open by default, frontier as an option

- **The builder calls one model alias, `builder`,** which the deployment maps in `models.yaml`. The default is **Qwen2.5 14B Instruct** (Apache-2.0), served by Ollama in the local stack.
- **A frontier model is a provider a deployment adds:** an OpenAI-compatible endpoint, with its key in OpenBao. **It's off by default.** Turning it on sends the builder's conversations, and the drafts, to that provider. The UI says so, wherever it's on.
- **An agent's own models are separate.** Each spec names its run-time models, as now, so the builder's model never decides what a published agent runs on.

### 5. The evaluation decides the default

Before the default is fixed, `evals/builder/` holds **20 realistic agent requests**:
- simple: classify, extract, route;
- connector-heavy: Resend, GitHub, Slack;
- with approvals;
- with knowledge and memory;
- some deliberately underspecified, which should get a clarifying question.

Each comes with the properties a good spec must have: connectors, actions, approvals before side effects, and paths its tests cover.

The harness runs the builder on each request, answering clarifying questions from a scripted answer sheet, and scores:

| Measure | Why |
| --- | --- |
| **Valid and tests pass** within the repair limit | The headline |
| Repair rounds needed | Cost, and how hard the model finds it |
| **Least privilege:** no action beyond the expected ones | Safety |
| Clarifying questions asked when needed, and not otherwise | Usefulness |
| Tokens, cost and time per request | What it costs to run |

Run on the local stack, it compares Qwen2.5 14B, Qwen2.5 32B, and a frontier model when one is configured. **The default is the smallest model that clears the bar** (review question 3). The results are committed in `docs/evals/builder.md`, and rerun when the builder or a candidate model changes.

### 6. The builder API

All through the gateway, with the identity and audit as now:

| | |
| --- | --- |
| `POST /v1/builder/sessions` | Start one (publisher, owner) |
| `POST /v1/builder/sessions/{id}/messages` | A user turn. The answer: questions, or a draft with its validation, tests and permission review |
| `GET /v1/builder/sessions/{id}` | The session: conversation, requirements, the current draft and its results |
| `POST /v1/builder/sessions/{id}/publish` | Publish the draft, as a new version, through the usual publishing |

### 7. The UI

A **Next.js** app (MIT), in `apps/builder-ui`, served by the stack:
- **sign-in** with Keycloak (OIDC with PKCE): the same identities, tenants and roles as the API;
- **build:** the chat; a preview of the draft spec (YAML) with a diff per turn; **the permission review**, every grant explained in plain words, which the user confirms; and the validation and test results;
- **publish:** a new version, then its release (canary or stable);
- **operate:** the tenant's runs, and **an approvals inbox** for people who hold an approval's role.

The UI only calls the REST API: no second back end, and no database access of its own.

## Consequences

- People can make agents without writing specs. Every agent the builder makes passes the same validation, permission review and tests as a hand-written one, and is published the same way.
- A weak builder model fails safely: it needs more repair rounds, or asks the user. It never publishes something broken or over-privileged, because the checks and the no-weakening guard aren't models.
- The repository gains a Node/TypeScript app, with its own lockfile, licence check and CI job (path-gated, like the other heavy jobs).
- The evaluation costs model time on each rerun, and its 20 requests need upkeep as connectors are added.
- Turning on a frontier model is a deployment's choice, with its data-handling consequences, and is never needed.

## Review questions

1. **The nine roles.** The guide's diagram isn't in the repository. Are these the right nine, or should some be merged or split?
2. **Durability.** A session as a Temporal workflow (proposed), or a plain request and response with the draft in the database? Workflows survive restarts mid-repair, but are heavier.
3. **The bar.** Proposed: **at least 16 of the 20 requests valid with their tests passing within 3 repairs, and every one least-privilege** (one extra action fails the model). Higher, lower, or different?
4. **UI scope for the first release.** Proposed: build, publish, runs and approvals. Or the builder only at first?

## Implementation

Issues, in order, once this is accepted:
1. Builder sessions: the workflow, its state, and the API (§3, §6).
2. The roles and their schemas, with the deterministic validator and test runner (§1).
3. The repair loop and the no-weakening guard (§2).
4. The `builder` model alias, Qwen2.5 14B in the local stack, and the optional frontier provider (§4).
5. The evaluation: 20 requests, the harness, and the first results (§5).
6. The UI: the app, Keycloak sign-in, and the CI job (§7).
7. The UI: build and publish (§7).
8. The UI: runs and the approvals inbox (§7).
9. The walkthrough, extended to building an agent in chat.
