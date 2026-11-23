# Builder UI

The chat builder's web app (ADR 0013 §7): sign in, describe an agent, review what it may do, publish it, and operate it. It's Next.js, it calls only the REST API, and it holds no data of its own.

- **Sign-in:** Keycloak, with OpenID Connect and PKCE through the realm's public `agent-builder` client. It uses the same identities, tenants and roles as the API. The session lives in the browser tab (`sessionStorage`).
- **The API:** the browser calls `/api/*` on this site. Next forwards each call, unchanged, to the gateway (`GATEWAY_URL`), so the gateway needs no CORS.

## Run it

The local stack serves it at <http://127.0.0.1:3000> (`builder-ui` in `deploy/compose`). Sign in as `alice` (password `alice-local-only`).

To work on it against a running stack:

```bash
cd apps/builder-ui
pnpm install
GATEWAY_URL=http://127.0.0.1:8480 pnpm dev      # http://127.0.0.1:3000
pnpm typecheck && pnpm test                    # what CI runs, with a build
```

## Configuration

These are fixed at build time; the Dockerfile takes them as build arguments.

| Variable | Default | |
| --- | --- | --- |
| `NEXT_PUBLIC_OIDC_AUTHORITY` | `http://127.0.0.1:8180/realms/agent-builder` | The realm's issuer, as the browser reaches it |
| `NEXT_PUBLIC_OIDC_CLIENT_ID` | `agent-builder` | A public client whose `webOrigins` lists this site's origin |
| `GATEWAY_URL` | `http://127.0.0.1:8480` (`http://gateway:8480` in the image) | Where `/api/*` goes |

## Licences

`scripts/check_ui_licenses.py` checks the production dependencies against `licenses.toml` (ADR 0006, ADR 0014). `sharp` isn't installed: the app optimizes no images.
