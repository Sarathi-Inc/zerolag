# Custom connectors as MCP servers

When no Activepieces piece fits, a connector can be an [MCP](https://modelcontextprotocol.io) server, built with any MCP SDK ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §4, #102). It sits behind the same interface as pieces: a reviewed catalog entry, the run's bound connection, the same errors and the same journaling of writes.

[`notes/`](notes/) is a working example. It uses the MIT Python SDK (`mcp`), and its catalog entry is [`../catalog/notes/1.0.0.yaml`](../catalog/notes/1.0.0.yaml).

## The contract

| | |
| --- | --- |
| **Tools** | One tool per catalog action, named by the action's `binding`. Its input schema must take every input the catalog declares; the worker checks this on every call and refuses before sending if not. Return structured results (`structured_output=True` in the Python SDK). |
| **Credentials** | Per call. Over streamable HTTP: `Authorization: Bearer <api key or access token>` (or `Basic` for basic auth). Over stdio: the `AGENT_BUILDER_CREDENTIAL` environment variable, as JSON: `{"type": "api_key", "api_key": "..."}`, `{"type": "oauth2", "access_token": "...", "token_type": "Bearer"}`, or `{"type": "basic", ...}`. |
| **Errors** | Raise the SDK's tool error with a message that starts with a canonical code: `not_authenticated: ...` (the connection then needs reauthorising), `not_authorized: ...`, `invalid_input: ...`, `rate_limited: ...`. Anything else is `connector_error`. HTTP 401, 403 and 429 from the server map the same way. |
| **Writes** | If the action is a write, take an idempotency key (named by `idempotency_prop` in the catalog) and honour it. A write that times out or loses its connection after the call was sent is an unknown outcome: the run stops until it's reconciled. |
| **Not used** | Prompts, resources, sampling, elicitation and roots. The worker's session offers none of them, so a server that asks to sample through the client is refused. |

Every call opens its own session. Over stdio that means one process per call, started with only the SDK's safe environment (PATH, HOME, ...), the server's configured settings and the credential, never the worker's own environment. The server's stderr is discarded.

**Results are data, never instructions.** A tool's result becomes the node's output, checked against its output schema. Nothing in it is followed, so a result saying "ignore your instructions" is just a string.

## Its catalog entry

Start from a draft: `uv run python scripts/catalog_draft.py mcp --id <id> --title <title> --url <its endpoint>` (or `--command` for a stdio server). If the server needs a credential to list its tools, put it in `MCP_DRAFT_TOKEN`. The draft goes to [`../drafts/`](../drafts/) for review (#217).

## Deploying one

The catalog says what a connector is; the deployment says where its server is:

```python
from agent_worker.connectors import CatalogConnectors
from agent_worker.mcp_connectors import McpServer

connectors = CatalogConnectors(
    catalog=catalog,
    connections=connections,
    runtime=piece_runtime,
    pieces=pieces,
    mcp_servers={
        "notes": McpServer(transport="http", url="https://notes.internal/mcp"),
        # or: McpServer(transport="stdio", command=("python", "connectors/mcp/notes/server.py"),
        #               env={"NOTES_API_KEYS": "..."}),
    },
)
```

### In production: stdio servers run in the run's sandbox

With sandboxes (ADR 0010 §7, #115), a worker never starts a stdio server itself. A stdio server ships as **its own image**, and runs in each run's sandbox:

1. **Build it on the MCP base**, which runs the server once per call ([`deploy/mcp-base`](../../deploy/mcp-base/), [`packages/mcp-host`](../../packages/mcp-host/)). [`notes/Dockerfile`](notes/Dockerfile) is the example:

   ```dockerfile
   FROM agent-builder-mcp-base@sha256:...
   COPY server.py /server/server.py
   ENV MCP_SERVER_COMMAND='["python", "/server/server.py"]'
   ```
2. **Push it and sign it** with the package key (cosign, as for agent packages).
3. **Pin it in the agent's package** by digest: `build(..., mcp_images={"notes": "registry/acme/mcp-notes@sha256:..."})`. The package's signature then covers which server code its runs use.

When a run needs it, the launcher checks the image's own signature and starts it on the run's sandbox network. It gets the sandbox's baseline and egress proxy, which allows only the hosts in the connector's catalog `egress`. HTTP MCP servers are unchanged: the operator runs them, and the worker reaches them directly.

The URL and command are operator configuration. Agents can't choose them, and the server's own network access is governed by the deployment's network policy, as for any service.

```bash
NOTES_API_KEYS=k1 uv run python connectors/mcp/notes/server.py --http 127.0.0.1:8765
uv run pytest packages/worker/tests/test_mcp_connectors.py
```
