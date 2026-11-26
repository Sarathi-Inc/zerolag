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

## Design system

The look is "Studio" (`docs/superpowers/specs/2026-11-26-ui-studio-design.md`): soft stone surfaces, a deep green ink, serif page titles, and a generated mark per agent.

- **Colours** are tokens in `styles/tokens.css`, light and dark. The page follows the system setting unless someone picks a mode in the sidebar, which is remembered in this browser (`lib/theme.ts`). `tests/tokens.test.ts` holds every text pair to 4.5:1 and every control edge to 3:1 (WCAG 2.2 AA).
- **Type:** Source Serif 4 for page titles, Inter for everything else, both bundled from npm and served by the app (ADR 0022); `ui-monospace` for code.
- **Components** are in `components/`: `AppShell` (the sidebar, a drawer on phones), `PageHeader`, `Button`, `Field`, `Status`, `List`/`Row`, `Panel`, `Tabs`, `CodeBlock`, `EmptyState`, `Skeleton`, `ConfirmDialog` (for anything that can't be undone), `Toast` and `AgentMark` (`lib/mark.ts`). Their styles are in `app/globals.css`, one section each.
- **`/design`** shows every component and variant, in both modes. It isn't linked from the app.

## Licences

`scripts/check_ui_licenses.py` checks the production dependencies against `licenses.toml` (ADR 0006, ADR 0014). `sharp` isn't installed: the app optimizes no images. The two fonts are OFL-1.1 (ADR 0022); their licence ships in `public/licenses/fonts.txt`.
