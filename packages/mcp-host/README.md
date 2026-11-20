# agent-mcp-host

Runs a custom connector's stdio MCP server inside a run's sandbox ([ADR 0010](../../docs/adr/0010-agent-packages-and-sandboxes.md) §7, #115).

A stdio MCP server ships as its own image, built on [`deploy/mcp-base`](../../deploy/mcp-base/). This package is that image's entrypoint. The sandbox launcher starts it in the run's sandbox, and the worker reaches it through the sandbox gateway:

```
worker ──▶ gateway ──▶ ab-mcp-<sandbox>-<source>:8484  POST /v1/call ──stdio──▶ the server (one process per call)
```

- **One process per call.** Each call starts the server afresh (`MCP_SERVER_COMMAND`, a JSON list). The process gets:
  - only the SDK's safe environment;
  - the image's own settings (`MCP_SERVER_ENV`, a JSON object);
  - the sandbox's egress proxy;
  - the call's credential, in `AGENT_BUILDER_CREDENTIAL`.

  Nothing outlives the call.
- **The same session rules as on the worker** (`session.call_tool`, which the worker also uses for HTTP MCP servers):
  - only the catalog's tool, with every declared input;
  - no sampling, elicitation or roots;
  - canonical error codes;
  - for a write, an unknown outcome once the call was sent.
- **Every call needs the sandbox's token.** Bodies are never logged.

| Setting | |
| --- | --- |
| `MCP_SERVER_COMMAND` | The server, as a JSON list: `["python", "/server/server.py"]` |
| `MCP_SERVER_ENV` | Non-secret settings for the server, as a JSON object |
| `MCP_HOST_TOKEN` | Set by the launcher: the sandbox's token |
| `MCP_TIMEOUT_SECONDS` | `60` per call |

```bash
uv run pytest packages/mcp-host   # the bridge, in process, with the example Notes server
```
