# Walkthrough: your first agent, on a laptop

This takes you from nothing to an agent that drafts a reply on a real model, waits for a person to approve it, sends it, and shows what it cost. Everything runs locally and is open source (ADR 0012 §8, #143).

You need Docker (with Compose) and [uv](https://docs.astral.sh/uv/). The first start downloads the services' images and two small local models (about 700 MB together).

## 1. Start the stack

```bash
docker compose -f deploy/compose/docker-compose.yaml up -d --build
```

The parts this walkthrough uses:

| Service | | |
| --- | --- | --- |
| Keycloak | `http://127.0.0.1:8180` | Sign-in. The dev realm has **alice** (`alice-local-only`): an owner and a `support_lead`. It also has **sam** (`sam-local-only`): a member. Both are in the `acme` organisation |
| Gateway | `http://127.0.0.1:8480` | The API: publishing, runs, approvals (`/docs` for all of it) |
| Worker | | Runs agents: models through the model proxy, costs through the ledger |
| Model proxy and Ollama | | `qwen2.5:0.5b` stands in for the examples' `example_provider` models |
| Temporal UI | `http://127.0.0.1:8080` | Every run's history (encrypted: decode it with `agent-worker codec-server`) |

## 2. Once: a tenant for the acme organisation

People sign in to a tenant through their organisation. Create one, let `acme` sign in to it, and give it some credit:

```bash
run="docker compose -f deploy/compose/docker-compose.yaml run --rm --no-deps platform-migrate"
TENANT=$($run platform-db create-tenant "Acme" --role agent_builder_app)
$run platform-db map-identity $TENANT http://127.0.0.1:8180/realms/agent-builder acme --role agent_builder_app
$run platform-db grant $TENANT 100 --role agent_builder_app
```

## 3. The whole thing, in one go

```bash
uv run python scripts/walkthrough.py
```

It prints each step: sam and alice sign in, alice publishes [`examples/reply-approval.yaml`](../examples/reply-approval.yaml), sam runs it, the model drafts a reply, sam can't approve it, alice can, and sam sees the result and the cost. The rest of this page shows the same steps by hand.

## 4. By hand

**Sign in.** Keycloak issues the token; the gateway checks it, and finds your tenant through your organisation. Nothing in a request can choose a tenant.

```bash
token() { curl -s http://127.0.0.1:8180/realms/agent-builder/protocol/openid-connect/token \
  -d grant_type=password -d client_id=agent-builder -d username=$1 -d password=$1-local-only \
  -d scope=openid | jq -r .access_token; }
ALICE=$(token alice); SAM=$(token sam)
curl -s http://127.0.0.1:8480/v1/whoami -H "Authorization: Bearer $SAM"
```

**Publish.** Only owners and publishers can. The spec must pass strict validation (warnings refuse it too), and every model must be priced and served. A published version never changes.

```bash
uv run python -c "import yaml,json; print(json.dumps({'spec': yaml.safe_load(open('examples/reply-approval.yaml'))}))" |
  curl -s -X POST http://127.0.0.1:8480/v1/agents -H "Authorization: Bearer $ALICE" \
    -H 'content-type: application/json' -d @-
```

**Run.** Sam starts a run. A small local model takes a few seconds, so the answer is usually `202` with a `status_url`. Follow it until it's `waiting`:

```bash
curl -s -X POST http://127.0.0.1:8480/v1/agents/reply-approval/runs -H "Authorization: Bearer $SAM" \
  -H 'content-type: application/json' -d '{"input": {"message": "I was billed twice this month."}}'
curl -s http://127.0.0.1:8480/v1/runs/<id> -H "Authorization: Bearer $SAM"
```

`pending` holds the draft to approve, its `payload_hash`, who may approve it (`support_lead`), and when the approval expires. The token that resumes the run never leaves the gateway.

**Approve.** Two things are needed: the platform's approve permission (owner or operator), and the approval's own role. Sam has neither, and is refused with a `403`. Alice has both, and approves the exact draft she was shown: a different `payload_hash` is refused.

```bash
curl -s -X POST http://127.0.0.1:8480/v1/runs/<id>/approvals/approve -H "Authorization: Bearer $ALICE" \
  -H 'content-type: application/json' -d '{"decision": "approved", "payload_hash": "<payload_hash>"}'
```

**See the result and the cost.**

```bash
curl -s http://127.0.0.1:8480/v1/runs/<id>/result -H "Authorization: Bearer $SAM"
curl -s http://127.0.0.1:8480/v1/runs/<id> -H "Authorization: Bearer $SAM" | jq '{usage, charges}'
curl -s http://127.0.0.1:8480/v1/runs -H "Authorization: Bearer $SAM"      # sam's runs
```

**See the run's trace.** Every gateway response has an `X-Trace-ID` header. Open <http://127.0.0.1:16686> and search for it, or for the `agent-gateway` service. One trace shows the request, the workflow, the model call through the proxy (with its tokens), and the node it ran for.

`charges` comes from the ledger: what the run was charged, what's held by calls in flight, and the most it can still cost.

## What's real here, and what's for development only

**Real, as in production:**
- the sign-in, tenant resolution, roles and the audit trail;
- strict publishing;
- the durable run on Temporal, with every payload encrypted;
- the model call through the proxy;
- the ledger's holds and charges;
- the approval bound to the exact action shown;
- the runs index.

**For development only:**
- **Keycloak** runs in development mode, with known passwords.
- **No packages are built,** so runs start from the published spec, and connector pieces run in the shared piece runtime, not in each run's sandbox. In production the gateway builds and signs a package for each version (`PackageBuilder`), and the worker runs with `SANDBOX_LAUNCHER_URL`.
- **Emit nodes are logged, not delivered.** The log has their metadata, never their payload. Webhooks (#142) will deliver them.
- **Limits and rechecks:** runs' authorisation is rechecked after an hour (removing a member stops their runs). Limits per caller are in place (120 requests a minute per caller, 100 active runs per tenant, unless an operator sets a tenant's own: `platform-db tenant-limits`).
