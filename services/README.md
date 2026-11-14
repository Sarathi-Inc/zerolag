# Services

This directory holds the platform services. The [technical guide](../docs/architecture/technical-guide-v2.1.md#4-system-architecture-four-planes) groups them into four logical planes. V1 may deploy several of them together; the boundaries matter more than the number of deployables.

Planned services, in [build order](../docs/architecture/technical-guide-v2.1.md#18-build-order):

| Service | Phase | Responsibility |
| --- | --- | --- |
| `worker` | 2 | Runs the engine on Temporal (workflows and activities). The phase 1 in-memory engine lives in [`packages/engine`](../packages/engine/). |
| `ingestion` | 3 | Asynchronous knowledge ingestion |
| `connection-service` | 4 | Connector interface, token vault, credential brokering |
| `sandbox-launcher` | 5 | Provisions and destroys per-run sandboxes |
| `gateway` | 6 | Authentication, tenant resolution, admission, rate limits |
| `model-proxy` | 7 | Provider custody, model allowlist, per-operation budgets |
| `ledger` | 7 | Credit reservations, append-only usage ledger, settlement |
| `platform-api` | 10 | Canonical execution API (FastAPI) and the REST surface |
| `adapters/mcp`, `adapters/a2a` | 11–12 | Protocol adapters over the canonical API |

Add each service as its own uv workspace member (or Node package) when work on it begins.
