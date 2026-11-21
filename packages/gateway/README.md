# agent-gateway

The single entry point to Agent Builder ([ADR 0012](../../docs/adr/0012-gateway-identity-and-rest-api.md)): identity (#137), authorisation and publishing (#138), runs through the REST API (#139), limits per caller (#140), runs' authorisation rechecks (#141), and webhooks (#142).

## Who is calling

Every request carries `Authorization: Bearer <credential>`:

| Credential | Checked against | Identity |
| --- | --- | --- |
| An **OIDC access token** from the identity provider (Keycloak in the local stack) | Signature (the issuer's keys, cached), issuer, audience, expiry | The tenant is the token's one organisation, mapped by `tenant_identities`. The principal is its subject, and its roles are the platform's own, from the roles claim |
| An **API key**, `abk_<prefix>_<secret>` | A SHA-256 hash, compared inside the database. The key must be neither revoked nor expired, and its tenant must be active | Its tenant and grants: roles, and optionally agents and connector actions. It's a service, unless it was created to act as its creator |

- **Nothing in a request decides identity.** A tenant, principal, role or connection in the body, query string or other headers is ignored (acceptance #22).
- **Roles:** `owner`, `admin`, `publisher`, `operator` and `member`. A key never gets roles its creator doesn't hold.
- **Every authenticated request is audited:** who, which credential, the method, the path, the status and the request ID, in an append-only table.
- **Every response has `X-Request-ID` and `X-Trace-ID`.** The second finds the request's trace, which follows its run through every service ([`packages/telemetry`](../telemetry/), #38).
- **Errors use the canonical envelope,** `{"error": {"code", "message", "retryable"}}`. A missing or bad credential is `401 not_authenticated`, and a missing role is `403 not_authorized`.

| Endpoint | |
| --- | --- |
| `GET /v1/whoami` | Who your credential says you are |
| `POST /v1/api-keys` | (owner, admin) A new key, shown once |
| `GET /v1/api-keys` | (owner, admin) The tenant's keys, without secrets |
| `POST /v1/webhooks` | (owner, admin) `{"url", "events", "include_output"}`: a destination, checked now and at every delivery. Its signing secret is shown once |
| `GET /v1/webhooks`, `DELETE /v1/webhooks/{id}` | (owner, admin) The tenant's webhooks; delete one (and its secret) |
| `GET /v1/webhooks/{id}/deliveries` | (owner, admin) The delivery log: attempts, last status and error, payloads with the output redacted |
| `GET /v1/members` | (owner, admin) Everyone who has signed in to the tenant, and who was removed |
| `DELETE /v1/members/{principal_id}` | (owner, admin) Remove a member: their sign-ins and the keys that act as them stop at once, and their runs stop at the next recheck. You can't remove yourself |
| `POST /v1/members/{principal_id}/reinstate` | (owner, admin) Undo a removal |
| `DELETE /v1/api-keys/{id}` | (owner, admin) Revoke one |
| `POST /v1/agents` | (owner, publisher) Publish a version: `{"spec": {...}}` |
| `GET /v1/agents` | The published agents, latest versions |
| `GET /v1/agents/{id}` | The latest version and its spec (`?version=` for another) |
| `GET /v1/agents/{id}/release` | Which versions new runs get, and each version's outcomes over the last 24 hours |
| `PUT /v1/agents/{id}/release` | (owner, publisher) `{"stable_version", "canary_version", "canary_percent"}` |
| `POST /v1/agents/{id}/release/promote`, `.../rollback` | (owner, publisher) The canary becomes stable, or new runs all get the stable version again |
| `PUT /v1/agents/{id}/bindings` | (owner, admin) Which connection each spec connector uses: `{"bindings": {"helpdesk": "<connection id>"}}` |
| `GET /v1/agents/{id}/bindings` | The agent's bindings |
| `POST /v1/agents/{id}/runs` | **create_run**: `{"input": {...}}`, optional `?version=` and `Idempotency-Key` |
| `GET /v1/runs` | **list_runs**: your own, or every run for owners, admins and operators. `?agent_id=`, `?status=`, `?limit=` (≤100), `?cursor=` |
| `GET /v1/runs/{id}` | **get_run**: status, reason, deadline, pending approvals and waits, usage and charges |
| `GET /v1/runs/{id}/result` | **get_result**: the output or the error; `202` while the run is still going |
| `POST /v1/runs/{id}/cancel` | **cancel_run** |
| `POST /v1/runs/{id}/approvals/{instance}` | **resume_run**: `{"decision": "approved" \| "rejected", "payload_hash": "...", "role": "..."}` |
| `POST /v1/runs/{id}/signals/{instance}` | **resume_run**: `{"signal": "...", "payload": {...}}` |
| `GET /openapi.json`, `/docs` | The API's description |

## What each role may do

| Operation | Roles |
| --- | --- |
| Publish an agent version | owner, publisher |
| Bind connections; manage API keys | owner, admin |
| Read agents; run them; see your own runs | every role |
| See every run | owner, admin, operator |
| Approve; cancel | owner, operator |

A key limited to some agents can't see or use any other. One table, `ALLOWED` in [`registry.py`](src/agent_gateway/registry.py), holds all of this.

## Publishing

A version publishes only if it's safe to run (acceptance #35). The gateway checks, in order:

1. **The caller's role.** A caller without one is refused before anything about the spec is said.
2. **Strict validation** against the deployment's connector catalog. A warning refuses too, and every problem is listed in `error.issues`.
3. **Models.** Every one, fallbacks included, must be priced by the rate card and served by the model catalog.
4. **The version is new.** A version is published once (`409` otherwise), and never changes after: only its status can (to retire it).

Where the deployment builds packages, a version is then built, pushed to the tenant's own repository (`agents/<tenant>/<agent>`), signed, and its SBOM attested ([`packages.py`](src/agent_gateway/packages.py), ADR 0010). The version records the signed reference, by digest.

**Connections are bound, never requested** (acceptance #22). An admin binds each of an agent's connectors to one of the tenant's connections. The connection must be for that connector, and active. A run's connector actions are the ones both the spec and the caller allow (acceptance #24): the gateway passes the caller's when a run starts (#139), and the engine intersects them with the spec's.

## Releases: canaries and rollbacks (#37)

Without a release, new runs get an agent's latest published version. A release pins the **stable** version, and can send a share of new runs (`canary_percent`) to a **canary**.

- **Sticky routing.** The same caller's same `Idempotency-Key` always gets the same version. A retry joins its run, and never starts a second one on the other version, which could repeat its side effects.
- **Runs keep their version.** A run is pinned to its version when it's admitted, so promoting or rolling back never touches runs in flight. A canary run waiting for an approval finishes on the canary. A rollback undoes no side effect, and no shared data: an agent's memories are read only through the categories each version declares.
- **Canaries keep the contract.** A canary must be the stable version's major version. A breaking change (another major) is run by asking for it: `?version=2.0.0`.
- **Judge it by its runs.** `GET …/release` reports each version's runs by status, over the last 24 hours, from the runs index.

## Runs

`create_run` admits a run in ADR 0012's order:
1. check the caller's role, and that a key limited to some agents may use this one;
2. resolve the published version and the admin's bindings. An unbound connector is `422 connection_required`;
3. check the tenant has credit (`402 budget_exceeded` otherwise);
4. record the run in the runs index;
5. start it.

The run's context is built by the gateway alone: tenant, principal, the caller's connector actions, and the bindings. If the run settles within `GATEWAY_SYNC_SECONDS`, the answer is `201` with the run. Otherwise it's `202` with `status_url` (and `Location`).

- **Idempotency.** The same `Idempotency-Key` from the same caller joins the same run. Another caller's same key is another run.
- **Who sees a run:** its caller, and owners, admins and operators. To anyone else, including other tenants, it's `404 execution_not_found`, so a run ID reveals nothing.
- **Deadlines and reasons (#16).** Every run shows `deadline_at`, and a failed or cancelled run its `reason`: `timeout`, `cancelled`, or an error code.
- **Approvals** need the `approve` permission (owner, operator) *and* one of the approval's own `approver_roles`. Those are roles from the identity provider beyond the platform's five, such as `finance_manager`, or an API key's `approver_roles`. The caller sends the `payload_hash` it was shown, so a decision applies only to that exact action. Tokens never leave the gateway.
- **Signals** come from the run's caller or an operator.
- **The runs index.** The gateway records each run at admission, and the worker records how it ended. `list_runs` reads the index, and refreshes the unfinished runs on the page from the runs themselves.

## Webhooks

**Events:** `run.finished`, `run.waiting_for_approval` and `run.needs_reconciliation`.
- Each is a JSON body with `id`, `type`, `created_at`, `attempt` and `data`. `data` holds the run's ID, agent, version, status and reason, plus the approval's roles, expiry and payload hash for an approval.
- The run's output and error details, and an approval's payload, go only to webhooks registered with `"include_output": true`.
- Tokens and credentials are never sent.

**Signing:**

```
Agent-Builder-Event: run.finished
Agent-Builder-Event-Id: <the same for every attempt: de-duplicate on it>
Agent-Builder-Delivery-Attempt: 1
Agent-Builder-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<body>">
```

Check the signature with the webhook's secret, and reject old timestamps (`agent_worker.webhooks.verify` does both).

**Destinations (acceptance #27)** are checked when a webhook is registered and again at every delivery, after DNS resolution:
- `https` only;
- no credentials in the URL;
- every resolved address must be public. Loopback, private, link-local, carrier-grade NAT, multicast, reserved and IPv4-mapped forms of them are refused, and cloud metadata addresses always are;
- the request goes to the address that was checked, with TLS verified against the name;
- redirects aren't followed.

An operator can allow internal networks (`WEBHOOK_ALLOWED_NETWORKS`, for an on-premises receiver) and plain `http` (`WEBHOOK_ALLOW_HTTP=1`, for local receivers only). Metadata addresses stay refused even then.

**Delivery** is a Temporal workflow per event and destination, which outlives the run. Up to 8 attempts are made, 30 seconds apart at first and doubling (about an hour in all), then it gives up. Every attempt is in the delivery log.

Signing secrets live in OpenBao's `webhooks` mount. The gateway may only write them (`deploy/openbao/webhooks-gateway.hcl`); workers read them, and tenant deletion removes them.

## A run's authorisation expires

Each run's trusted context carries `authorized_until`, an hour after admission by default (`GATEWAY_AUTHORIZATION_SECONDS`). After that, the worker rechecks before the run's next connector call (acceptance #26):
- the tenant is still active;
- the member is still a member;
- the API key that started the run is neither revoked nor expired;
- every bound connection is still active and usable.

Only then does it renew the authorisation for another period. Otherwise the run stops there, before the call, with `not_authorized` and the reason `authorization_lapsed`. A worker that can't make the recheck never renews.

## Limits

| | | Over it |
| --- | --- | --- |
| **Requests a minute, per caller** | A token bucket per API key and per member, in the database, so every gateway shares it. A key has its own bucket, even when it acts as its creator | `429 rate_limited`, with `Retry-After` |
| **Active runs, per tenant** | Runs not yet finished, including ones waiting on an approval. Counted and recorded in one locked transaction, so two requests can't both take the last slot. A retry with the same `Idempotency-Key` joins its run and isn't counted again | `429 rate_limited`, with `Retry-After` |
| **The plan** | A tenant's caps on its runs' limits: `max_duration_seconds`, `max_cost_credits`, `max_model_tokens`, `max_connector_calls`, `max_parallel_nodes` and `max_payload_bytes`. Each run gets the lower of the spec's and the plan's. A plan never loosens a spec, and the published (or signed) spec never changes | The run stops at the tighter limit |

Operators set a tenant's own limits (the app may only read them). A tenant without them gets the gateway's defaults:

```bash
uv run platform-db tenant-limits <tenant-id> --rpm 60 --max-active-runs 20 \
    --plan max_cost_credits=5 --plan max_duration_seconds=600
```

## Running it

| Setting | |
| --- | --- |
| `AGENT_BUILDER_DATABASE_URL` | The platform database |
| `OIDC_ISSUER` | The identity provider's issuer, exactly as in its tokens. Unset: API keys only |
| `OIDC_AUDIENCE` | Default `agent-builder` |
| `OIDC_JWKS_URL` | Its signing keys. Default: Keycloak's path under the issuer |
| `OIDC_ORGANIZATION_CLAIM`, `OIDC_ROLES_CLAIM` | Default `organization`, `realm_access.roles` |
| `GATEWAY_HOST`, `GATEWAY_PORT` | Default `127.0.0.1:8480` |
| `GATEWAY_CATALOG` | Connector catalog directories, comma-separated. Default `connectors/catalog` |
| `GATEWAY_RATES`, `GATEWAY_MODELS` | The rate card and model catalog that publishing checks models against |
| `GATEWAY_SYNC_SECONDS` | How long `create_run` waits for a run to settle. Default 10 |
| `GATEWAY_CALLER_RPM`, `GATEWAY_MAX_ACTIVE_RUNS` | The default limits for tenants without their own. Default 120 requests a minute per caller, and 100 active runs. 0 means unlimited |
| `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`, `AGENT_TASK_QUEUE` | Where runs go. Default `127.0.0.1:7233`, `dev`, `agents-standard` (the workers' default) |
| `S3_ENDPOINT`, `OPENBAO_ADDR` | The payload store and keys: the same as the workers' |
| `PACKAGE_PUBLIC_KEY` | A file holding the key packages are signed with. Unset, runs start from the published spec (development) |

A new tenant, which organisation signs in to it, and some credit to run with:

```bash
uv run platform-db create-tenant "Acme" --role agent_builder_app        # prints its ID
uv run platform-db grant <tenant-id> 100 --role agent_builder_app
uv run platform-db map-identity <tenant-id> http://127.0.0.1:8180/realms/agent-builder acme \\
    --role agent_builder_app
```

The local stack runs Keycloak on `127.0.0.1:8180`, with the dev realm `deploy/keycloak/agent-builder-realm.json`. It holds alice, password `alice-local-only`, a member of the `acme` organisation with every role. The gateway runs on `127.0.0.1:8480`:

```bash
TOKEN=$(curl -s http://127.0.0.1:8180/realms/agent-builder/protocol/openid-connect/token \\
  -d grant_type=password -d client_id=agent-builder -d username=alice -d password=alice-local-only \\
  -d scope=openid | jq -r .access_token)
curl -s http://127.0.0.1:8480/v1/whoami -H "Authorization: Bearer $TOKEN"
```

```bash
AGENT_BUILDER_DATABASE_URL=... uv run pytest packages/gateway   # a local issuer, minted tokens
```
