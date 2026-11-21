# agent-telemetry

OpenTelemetry for Agent Builder's services (technical guide §17, acceptance #38): one trace per request follows a run through the gateway, Temporal, the worker, the model proxy and the connector runtime.

| Span | From | Carries |
| --- | --- | --- |
| `POST /v1/agents/{agent_id}/runs` (any route) | the gateway | `tenant.id`, `execution.id`, `agent.id`, `agent.version`, `request.id`, the status |
| `StartWorkflow:…`, `RunWorkflow:…`, `StartActivity:…`, `RunActivity:…` | Temporal's tracing interceptor, on the platform's client (`connect_client`) | |
| `RunActivity:agent.model`, `RunActivity:agent.connector` | the worker | `tenant.id`, `execution.id`, `agent.id`, `agent.version`, `node.id`, the attempt, the provider and model or the connector and action, tokens and cost, the outcome or error code |
| `model.complete` | the model proxy | the run's IDs, the provider, the model asked for and served, tokens, the outcome |

- **The connector runtime** exports no spans. In a sandbox it may reach only the run's allowed hosts, never a collector. It gets the trace context with each call, and puts `trace_id` on its log lines.
- **The model proxy's log lines** carry `trace=` too.
- **Every gateway response** has `X-Trace-ID`, so a support request can find its trace.
- **Never recorded:** `attributes()` drops anything named like a credential (an authorization header, a token, a key, a secret, a password, a cookie), and any value shaped like one (a bearer token, an `abk_` key, an `sk-` key, a JWT). As defence in depth, the collector deletes authorization and cookie headers (`deploy/otel/collector.yaml`).
- **Status polls are dropped.** `QueryWorkflow:record` and `HandleQuery:record` spans say only "someone asked how the run is doing", and a run's trace would be mostly those.

## Running it

Set `OTEL_EXPORTER_OTLP_ENDPOINT` (the local stack: `http://otel-collector:4318`) and each service sends its spans there over OTLP/HTTP. Unset, nothing is exported. The local stack runs the OpenTelemetry Collector and Jaeger (both Apache-2.0); find a run's trace at <http://127.0.0.1:16686>.
