# Agent Builder

Agent Builder turns a chat instruction into a working agent. Other apps and agents can call that agent over **REST**, **MCP** or **A2A**.

The builder writes a **spec**, not application code. The spec is validated and tested, then packaged as an immutable, signed artifact. Once published, the agent runs on durable, tenant-isolated infrastructure and no longer needs the builder.

> **Status: pre-alpha.** Phase 1 is in place: specs are modelled, validated in four stages, and run by an in-memory engine with fake model and connector executors. Nothing talks to real providers yet. Expect breaking changes everywhere.

## Core ideas

- **The spec is the source of truth.** Each version fixes the agent's behaviour, permissions and limits.
- **Packages never hold data or secrets.** Customer data, credentials and run state live in platform services.
- **Every run is durable.** Each run has a saved identity, state, checkpoints and a final outcome.
- **Tenant boundaries are enforced outside the model.** A prompt is never an authorization mechanism.
- **Usage is metered centrally.** Every billable event traces back to a tenant, caller, agent version and run.

Read the full design in the [technical guide (V2.1)](docs/architecture/technical-guide-v2.1.md).

## Repository layout

```
.
├── apps/               User-facing applications (builder UI, phase 9)
├── deploy/compose/     Local development stack (docker compose)
├── docs/
│   ├── architecture/   Technical guide and design documents
│   └── adr/            Architecture Decision Records
├── examples/           Example agent specs, valid and deliberately invalid
├── packages/
│   ├── agent-spec/     Agent spec models, validation and the agent-spec CLI
│   └── engine/         Deterministic in-memory engine with replay and checkpoints
└── services/           Platform services (gateway, orchestrator workers, model proxy, ...)
```

## Roadmap

The engine and platform foundations come before the chat builder. Phases 1–8 must prove the runtime with hand-written specs before the builder is introduced.

| Phase | Scope |
| --- | --- |
| 1 | Spec schema and deterministic engine |
| 2 | Durable execution (Temporal) |
| 3 | Data foundation (PostgreSQL + RLS, object storage, pgvector) |
| 4 | Connector foundation and first five connectors |
| 5 | Isolated package runtime (signed OCI, per-run sandboxes) |
| 6 | Gateway and identity |
| 7 | Model proxy and usage ledger |
| 8 | Testing and observability |
| 9 | Chat builder |
| 10–12 | REST API, MCP adapter, A2A adapter |
| 13 | Advanced capabilities |

See [§18 Build order](docs/architecture/technical-guide-v2.1.md#18-build-order) and [§19 V1 acceptance criteria](docs/architecture/technical-guide-v2.1.md#19-v1-acceptance-criteria).

## Getting started

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                 # create the virtualenv and install the workspace
uv run pytest           # run tests
uv run ruff check .     # lint
uv run ruff format .    # format

uv run agent-spec validate path/to/agent.yaml   # check an agent spec
```

To run the whole platform on a laptop (sign in, publish an agent, run it on a real local model, approve it, and see what it cost), follow the [walkthrough](docs/walkthrough.md). The services themselves are described in [`deploy/compose`](deploy/compose/).

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md) first. Significant design changes go through an [ADR](docs/adr/).

Do not report security issues in public issues. See [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE)
