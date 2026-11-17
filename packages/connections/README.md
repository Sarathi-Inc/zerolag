# agent-connections

Connections: a tenant's authorised accounts at a provider, and their credentials ([ADR 0009](../../docs/adr/0009-connector-runtime-and-connections.md) §5, #99).

| Where | What |
| --- | --- |
| PostgreSQL, `connections` table (migration `0010`) | Owner, sharing, connector, scopes, status, health, timestamps. **Never a secret.** Forced row-level security, like every tenant table (ADR 0007). |
| OpenBao KV v2, mount `connections` | `<tenant>/<connection>`: tokens, an API key, or the PKCE verifier while an authorisation is pending. `apps/<connector_id>`: the deployment's OAuth client. |

The worker's OpenBao policy is [`deploy/openbao/connections-worker.hcl`](../../deploy/openbao/connections-worker.hcl). It can read and write connection secrets, list them only one tenant at a time, read OAuth clients but not change, list or delete them, and use the payload-codec transit key. Nothing else.

## Ownership

- **Personal:** owned by one principal and usable only by them, e.g. "send from my Gmail".
- **Shared:** owned by the tenant and usable by every principal in it, or only by those in `shared_with`, e.g. a team Slack bot.

A connection someone can't use looks missing to them (`ConnectionNotFound`). Managing a connection (revoking it, authorising it again) is for its owner, or for whoever set up a shared one. Tenant admin roles arrive with the gateway in phase 6.

## Using it

```python
from agent_connections import ConnectionService, OpenBaoKV
from agent_spec.catalog import load_catalog

service = ConnectionService(db, OpenBaoKV(addr, token), load_catalog("connectors/catalog"))

# An API key: active at once.
c = await service.create_with_secret(
    tenant, "alice", connector_id="weather", display_name="Weather", credential={"api_key": key}
)

# OAuth2 with PKCE: send the user to `url`. The callback gives back `state` and `code`.
pending, url = await service.begin_oauth(
    tenant, "alice", connector_id="gmail", display_name="Alice's Gmail", redirect_uri=callback
)
c = await service.complete_oauth(tenant, "alice", state=state, code=code)

# For one connector call:
cred = await service.credential(tenant, c.id, principal_id="alice", connector_id="gmail")
```

`credential()` checks that the connection exists, is the expected connector, is active and may be used by the principal. An access token within a minute of expiry is **refreshed single-flight**: under a row lock, so two workers can't both spend a rotating refresh token. Under that lock the status and the principal's permission are **checked again** before the token is renewed (acceptance #26), so a connection revoked or unshared while a call waited isn't renewed. The credential holds the access token only, never the refresh token, and its `repr` doesn't show the secret.

| The provider... | Then |
| --- | --- |
| refuses a refresh (`invalid_grant`) | `NeedsReauth`. The connection becomes `needs_reauth` until the owner runs `reauthorize` and completes it again. |
| fails or can't be reached | `RefreshUnavailable`, which is retryable. The connection stays `active`, with health `failing`. |
| rejects the token on a call (401) | The connector activity calls `mark_needs_reauth` (#101) |

An authorisation callback must come from the principal who started it, within 10 minutes, and only once.

## Ending

- `revoke` revokes at the provider if it has a revocation endpoint, deletes the secret, and keeps the row as `revoked`.
- User deletion (`forget_principal`) removes the user's own connections and secrets, and removes them from sharing lists.
- Tenant deletion (`delete_tenant_secrets`) revokes what the providers can revoke, then deletes every secret under the tenant's path.

The deletion workflows (#82) call these. See [data deletion](../../docs/operations/data-deletion.md).

## Tests

```bash
uv run pytest packages/connections          # needs AGENT_BUILDER_DATABASE_URL; OpenBao tests need AGENT_BUILDER_OPENBAO_ADDR
```

A small OAuth2 provider in `tests/oauth_provider.py` checks PKCE, rotates refresh tokens, and can refuse or fail.
