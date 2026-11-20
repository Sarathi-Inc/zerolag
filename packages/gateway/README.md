# agent-gateway

The single entry point to Agent Builder ([ADR 0012](../../docs/adr/0012-gateway-identity-and-rest-api.md)): identity (#137), authorisation and publishing (#138), and the REST API next (#139-#143).

## Who is calling

Every request carries `Authorization: Bearer <credential>`:

| Credential | Checked against | Identity |
| --- | --- | --- |
| An **OIDC access token** from the identity provider (Keycloak in the local stack) | Signature (the issuer's keys, cached), issuer, audience, expiry | The tenant is the token's one organisation, mapped by `tenant_identities`. The principal is its subject, and its roles are the platform's own, from the roles claim |
| An **API key**, `abk_<prefix>_<secret>` | A SHA-256 hash, compared inside the database. The key must be neither revoked nor expired, and its tenant must be active | Its tenant and grants: roles, and optionally agents and connector actions. It's a service, unless it was created to act as its creator |

- **Nothing in a request decides identity.** A tenant, principal, role or connection in the body, query string or other headers is ignored (acceptance #22).
- **Roles:** `owner`, `admin`, `publisher`, `operator` and `member`. A key never gets roles its creator doesn't hold.
- **Every authenticated request is audited:** who, which credential, the method, the path, the status and the request ID, in an append-only table.
- **Errors use the canonical envelope,** `{"error": {"code", "message", "retryable"}}`. A missing or bad credential is `401 not_authenticated`, and a missing role is `403 not_authorized`.

| Endpoint | |
| --- | --- |
| `GET /v1/whoami` | Who your credential says you are |
| `POST /v1/api-keys` | (owner, admin) A new key, shown once |
| `GET /v1/api-keys` | (owner, admin) The tenant's keys, without secrets |
| `DELETE /v1/api-keys/{id}` | (owner, admin) Revoke one |
| `POST /v1/agents` | (owner, publisher) Publish a version: `{"spec": {...}}` |
| `GET /v1/agents` | The published agents, latest versions |
| `GET /v1/agents/{id}` | The latest version and its spec (`?version=` for another) |
| `PUT /v1/agents/{id}/bindings` | (owner, admin) Which connection each spec connector uses: `{"bindings": {"helpdesk": "<connection id>"}}` |
| `GET /v1/agents/{id}/bindings` | The agent's bindings |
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

A new tenant, and which organisation signs in to it:

```bash
uv run platform-db create-tenant "Acme" --role agent_builder_app        # prints its ID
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
