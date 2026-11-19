# Piece runtime

Runs vetted [Activepieces](https://github.com/activepieces/activepieces) piece actions for Agent Builder's connectors, one per request ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §2, #100). It's our own small Node 22 service, not the Activepieces server, with **no npm dependencies**. Apache-2.0; the pieces it runs are MIT.

Only the worker's connector activity calls it, with a bearer token, over a local channel.

| Endpoint | |
| --- | --- |
| `GET /healthz` | Loaded pieces, and any bundle refused at start |
| `GET /v1/pieces` | Each piece's version, SHA-256 and actions |
| `POST /v1/run` | `{piece, action, credential, props, egress, writes, call}` returns `{ok, output, files}` or `{ok: false, error: {code, message, retryable}}` |

## What it guarantees

- **Only vetted bundles run.** At start it hashes every bundle listed in `connectors/pieces.lock`. One that doesn't match, or is missing, is refused and named in `/healthz`. The bytes it hashed are the bytes that run, and the file is never read again (acceptance #36).
- **One fresh worker thread per call.** No module state is shared between calls or tenants. Each call has a timeout, which kills even a busy loop, and a memory limit.
- **Only the context we support.** The piece gets `auth` (the connection's credential, converted to the piece's auth shape), `propsValue` (with the piece's defaults), an in-memory `store` for that call, and `files`, which come back to the caller to store under the tenant's prefix. `executionType` is always `BEGIN`, and `run.stop` and `run.respond` do nothing. Using `server`, `flows`, `connections`, `project`, `tags`, `agent` or `step` fails the call; it isn't faked. Pausing and waitpoints are refused, because waiting is the workflow's job.
- **Network only to the connector's hosts, over HTTPS.** The caller passes the catalog entry's `egress`. Requests anywhere else (cloud metadata addresses, other hosts, plain HTTP) are refused, through `fetch`, `http`, `https`, `net` and `tls`.
- **In a sandbox, through its egress proxy.** With `EGRESS_PROXY=http://egress:4750` (the launcher sets it), every TLS connection a piece opens is tunnelled through the sandbox's proxy with CONNECT, under whichever HTTP library it uses (axios with `proxy: false`, as Slack's client sets, skips Node's own proxy support), and TLS stays end to end with the provider. Plain TCP and ports other than 443 are refused before anything leaves. The proxy checks the destination again ([`deploy/egress`](../../deploy/egress/)).
- **TLS checks stay on.** Activepieces' HTTP client sets `NODE_TLS_REJECT_UNAUTHORIZED=0` on every request, which would turn off certificate checks for the whole process. The runtime ignores that setting, and a test proves a self-signed server is still refused.
- **No child processes, workers or inspector** from a piece. A library may import them when it loads (google-auth-library imports `child_process`, for gcloud), but using them fails the call. The image also runs under Node's permission model, which forbids child processes and writing files.
- **No secrets in logs.** A piece sees an empty environment, so not the runtime's token. Its stdout and stderr are dropped. The runtime logs IDs and outcomes only, never credentials, props or outputs.
- **Errors normalised** (ADR 0009 §6): 401 becomes `not_authenticated`, 403 `not_authorized`, 429 `rate_limited` (retryable), other 4xx `invalid_input`, and 5xx or network failures `connector_error` (retryable). Messages carry the provider's short error, never the request. A catalog entry's `errors` refine this in the worker.
- **Retries are the workflow's, not the library's.** Client libraries retry on their own: Slack's client sleeps out a 429 and retries for up to half an hour, and retries `chat.postMessage` after a 5xx; Google's retries reads. So the provider's first answer ends the call when retrying it isn't safe or isn't ours to do: a 429 (or a 403 that says it's a rate limit, as GitHub's does), on any request, ends it as `rate_limited` with the provider's Retry-After; a 5xx on a request that changes something, in an action the catalog marks `writes`, ends it at once. After that, nothing more leaves the call. The workflow retries durably, honouring Retry-After, and never resends a write whose outcome is unknown.

## Running it

```bash
uv run python scripts/build_pieces.py        # build the pieces into ./pieces, verified against the lock
PIECE_RUNTIME_TOKEN=$(openssl rand -hex 24) node src/server.js
npm test                                     # the runtime's own tests (a test piece, no network)
uv run pytest scripts/test_pieces.py         # each adopted piece's conformance cases
```

The local stack builds and runs it as `piece-runtime` on `127.0.0.1:8484`, read-only and with no capabilities. The image build rebuilds every piece from source and fails if a hash differs from the lock.

The Dockerfile builds two images:
- **The shared runtime**, the default target: the runtime with every adopted piece, for development and tests.
- **The base for agent packages**, `--target base`: the runtime and no pieces. An agent package adds only its own pieces and lock under `/agent` ([`packages/packaging`](../../packages/packaging/)), so a run's sandbox holds only the code its agent uses (#115).

| Setting | Default |
| --- | --- |
| `PIECE_RUNTIME_TOKEN` | required, at least 16 characters |
| `PIECE_RUNTIME_HOST`, `PIECE_RUNTIME_PORT` | `127.0.0.1`, `8484` |
| `PIECES_LOCK`, `PIECES_DIR` | `connectors/pieces.lock`, `./pieces` |
| `PIECE_RUNTIME_TIMEOUT_MS` | `60000` per action |
| `PIECE_RUNTIME_CONCURRENCY` | `8` actions at once; beyond that a retryable 503 |
| `EGRESS_PROXY` | unset; in a sandbox, `http://egress:4750`, its egress proxy |
