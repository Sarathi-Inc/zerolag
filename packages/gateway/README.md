# agent-gateway

The single entry point to Agent Builder ([ADR 0012](../../docs/adr/0012-gateway-identity-and-rest-api.md)): identity now (#137); authorisation, publishing and the REST API next (#138-#143).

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
| `GET /openapi.json`, `/docs` | The API's description |

## Running it

| Setting | |
| --- | --- |
| `AGENT_BUILDER_DATABASE_URL` | The platform database |
| `OIDC_ISSUER` | The identity provider's issuer, exactly as in its tokens. Unset: API keys only |
| `OIDC_AUDIENCE` | Default `agent-builder` |
| `OIDC_JWKS_URL` | Its signing keys. Default: Keycloak's path under the issuer |
| `OIDC_ORGANIZATION_CLAIM`, `OIDC_ROLES_CLAIM` | Default `organization`, `realm_access.roles` |
| `GATEWAY_HOST`, `GATEWAY_PORT` | Default `127.0.0.1:8480` |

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
