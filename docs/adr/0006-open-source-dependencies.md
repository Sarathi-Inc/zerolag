# 0006. Open-source dependency choices

- Status: accepted
- Date: 2026-11-14 (proposed), 2026-11-14 (accepted)

## Context

[ADR 0005](0005-temporal-deployment.md) set a project-wide constraint: **Agent Builder is open source, so every dependency must be open source and self-hostable.** Anyone must be able to run the complete system from this repository without a vendor account, a commercial licence or a managed service, and the hosted service runs on that same stack.

Several defaults in the technical guide ([§3](../architecture/technical-guide-v2.1.md#v1-default-decisions) and [§20](../architecture/technical-guide-v2.1.md#20-open-decisions-and-technology-choices)) assume managed or vendor services ("managed cloud secrets service or Vault", "managed equivalent" for Redis, "evaluate Composio, Nango or Arcade"). Some well-known projects have also moved from open-source to source-available licences in recent years. This ADR does two things:

1. It sets a **licence policy** that every current and future dependency must meet.
2. It picks an **open-source default for each infrastructure role** in the guide.

Licences change. Each choice below states the licence as understood when this ADR was written, and must be re-checked when the dependency is first added (see *Enforcement*).

## Decision

### 1. Licence policy

| Category | Allowed | Examples |
| --- | --- | --- |
| **Libraries we import or link** (Python, JavaScript) | Permissive OSI licences, plus weak copyleft that applies per file | MIT, BSD-2/3, Apache-2.0, ISC, PostgreSQL, PSF, MPL-2.0 |
| **Services we run as separate processes**, unmodified | Everything above, plus strong copyleft | GPL-2.0/3.0, AGPL-3.0 |
| **Never allowed** | Source-available or proprietary licences, and anything that restricts use or offering as a service | BSL/BUSL, SSPL, Elastic License 2.0, RSAL, Commons Clause, "fair source" licences, proprietary SDKs or services that something depends on |

- AGPL services are acceptable because we run them unmodified and talk to them over the network. If we ever **modify** an AGPL service, the modified source must be published. That's compatible with this project being open source, but it needs an explicit note in the PR.
- **Integrations are not infrastructure.** Connectors to Gmail, a CRM or a billing system, and adapters for proprietary model APIs, are allowed: they are what users choose to connect to. The rule is that the platform must **run fully without them** (see *Models*).

### 2. Defaults per role

| Role (guide reference) | Previous default | Open-source default | Licence | Notes |
| --- | --- | --- | --- | --- |
| Orchestration (§9) | Temporal, preferably managed | Temporal server, self-hosted | MIT | ADR 0005 |
| Primary database (§12) | Managed PostgreSQL | **PostgreSQL**, self-hosted | PostgreSQL | Point-in-time recovery with an open-source backup tool such as pgBackRest (MIT) |
| Vector search (§12) | pgvector | **pgvector** | PostgreSQL | Unchanged |
| Cache and coordination (§12) | Redis | **Valkey** | BSD-3-Clause | Linux Foundation fork of Redis 7.2, wire-compatible. Redis itself has changed licence more than once since 2024, and a permissive fork avoids depending on that. Code uses a RESP-compatible client only. |
| Object storage (§12) | S3-compatible service | **Any S3-API store; the reference setup uses SeaweedFS** | Apache-2.0 | Code uses the S3 API only. Ceph RGW (LGPL) and Garage (AGPL-3.0) also work, and tests use an in-process S3 fake. MinIO (AGPL-3.0) isn't in the reference setup because its community edition has been reduced recently. |
| Secrets and credential custody (§11, §17) | Managed cloud secrets service or Vault | **OpenBao** | MPL-2.0 | Linux Foundation fork of Vault. HashiCorp Vault moved to the BSL in 2023 and is not allowed. Also holds payload-codec keys (ADR 0005). |
| Identity provider for users and service accounts (§14, §17) | not specified | **Keycloak** | Apache-2.0 | OIDC and OAuth 2.0 for platform users and service identities. The gateway verifies tokens; Keycloak never authorises agent actions by itself. |
| Connector layer (§11) | Evaluate Composio, Nango or Arcade | **Activepieces pieces (MIT) for tool integrations; custom MCP connectors for additional requirements**, all behind our connector interface | MIT; MCP SDKs MIT or Apache-2.0 | See *3. Connector layer* below |
| Model proxy (§14) | Custom provider adapter service | Custom (this repo) | Apache-2.0 | Must support at least one **open-weight model server** through an OpenAI-compatible API, for example vLLM (Apache-2.0) or Ollama (MIT). Proprietary model APIs are optional adapters. |
| Package registry (§8, §15) | Signed registry | **CNCF Distribution** (reference), Harbor (optional) | Apache-2.0 | Any OCI-compliant registry works. |
| Package signing and supply chain (§7, §16) | not specified | **Sigstore cosign** (signing), **Syft** (SBOM), **Trivy** (scanning) | Apache-2.0 | Signatures are verified before execution (acceptance criterion #36). Keyless signing must not depend on a public service for self-hosters: key-based signing with keys in OpenBao is the default. |
| Sandbox isolation (§8) | Evaluate gVisor; microVM later | **gVisor** first, **Firecracker** for the higher tier | Apache-2.0 | As in the guide. The release gate records the chosen tier. |
| Egress proxy (§8) | not specified | **Envoy** | Apache-2.0 | Allowlisting, SSRF and DNS-rebinding checks happen in our policy layer around it. |
| Observability (§17) | OpenTelemetry-compatible stack | **OpenTelemetry Collector**, **Prometheus**, **Jaeger**; **Grafana** and **Loki** for dashboards and logs | Apache-2.0; Grafana and Loki are AGPL-3.0 | Grafana and Loki run as unmodified services, as the policy allows. OpenSearch (Apache-2.0) is the alternative for logs. |
| Container runtime and hosting (§15, §20) | Managed container platform | **Docker** hosts with `docker compose` (reference); Kubernetes later | Apache-2.0 | Matches ADR 0005. |
| Builder UI, platform API, validation (§20) | Next.js, FastAPI, JSON Schema + Pydantic | Unchanged | MIT | Already compliant |

### 3. Connector layer

The guide wants pre-built, reviewed connectors behind one internal interface, with token custody, tenant isolation and audit under platform control (§11). Rather than writing every integration ourselves, we **reuse open-source integration frameworks that also let us write custom integrations**, and keep our own interface, connection service and catalog in front of them.

#### Candidates, with licences as found in each repository on 2026-11-14

| Framework | Licence | Self-hostable without a vendor service | Custom integrations | Verdict |
| --- | --- | --- | --- | --- |
| **Activepieces "pieces"** | MIT, except the `ee` directories (commercial) | Yes: the pieces framework and community pieces are plain npm packages | TypeScript SDK (`@activepieces/pieces-framework`); about 750 community pieces | **Adopt for tool integrations.** We use the framework and pieces only, not the Activepieces server, whose connection, OAuth-app and secret-manager features sit in its commercial `ee` code. |
| **MCP servers** (Model Context Protocol) | Open protocol; reference servers MIT, moving to Apache-2.0; community servers vary | Yes | Any language, using the official SDKs | **Adopt for additional requirements:** custom MCP connectors we write, plus third-party MCP servers that pass a licence check |
| Apache Camel | Apache-2.0 | Yes | Java components | Optional later, for enterprise systems (JMS, SAP, files); JVM-only |
| Nango | Elastic License 2.0, including its SDKs (`@nangohq/node`, `@nangohq/frontend`) | **No:** since 2026-09-21, self-hosting ("BYOC" or "Self-Managed") requires a paid Enterprise plan with a signed licence key, and the prebuilt integration catalog is a private repository | Yes, as "functions" | **Rejected:** see *Why not Nango* below |
| Airbyte | Elastic License 2.0 (platform) | — | — | **Rejected:** source-available; built for data sync rather than actions |
| Pipedream | Pipedream Source Available License | — | — | **Rejected:** source-available |
| n8n | Sustainable Use License ("fair-code") | — | — | **Rejected:** not an OSI licence |
| Composio | MIT SDK | **No:** tools run through Composio's hosted API, which needs an API key | — | **Rejected:** depends on a proprietary service |
| Arcade (`arcade-mcp`) | MIT framework | **Partly:** OAuth and token injection are handled by Arcade's service | Python | **Rejected as a whole:** token custody must be ours. Its MIT tool code may still be reused behind our auth. |
| Windmill | AGPL-3.0 plus proprietary enterprise code | Yes | Scripts | **Not used:** a workflow engine that overlaps Temporal |

#### Why not Nango

Nango is technically strong: OAuth setups for hundreds of APIs, token refresh, a proxy, actions and syncs. It was evaluated in detail and rejected:

1. **Licence.** The Elastic License 2.0 is not an OSI licence. It forbids providing the software *"as a hosted or managed service, where the service provides users with access to any substantial set of the features"*, which our hosted product would do. It would also pass that restriction on to anyone self-hosting Agent Builder, which conflicts with our Apache-2.0 licence. Its SDKs are ELv2 too, so we couldn't even import them.
2. **Self-hosting requires a paid plan.** Nango's documentation and changelog (2026-09-21) say both self-hosting modes require an Enterprise subscription. The remaining free image strips the runner, jobs and persist services, which leaves roughly login and proxy only.
3. **Catalog access.** The prebuilt integration catalog for self-managed instances is a private repository, and needs a token from Nango.
4. **Token custody.** Credentials would live in Nango's database, not under our connection service and OpenBao (§11).

Nango's main strength, ready-made OAuth setups for many APIs, is covered another way: each Activepieces piece declares its own authentication (OAuth URLs and scopes, or custom key fields), and our connection service runs the flows from those declarations.

*Possible later:* an **optional** adapter for customers who already run Nango Enterprise themselves. It would call Nango's REST API, so no ELv2 code would enter this repository, and the platform would still run fully without it. It's built only if a real customer asks.

#### How it fits together

- **The connection service is ours.** It runs OAuth flows, keeps tokens in OpenBao, serialises refreshes, and injects a short-lived credential into each call (§11). No framework ever stores tokens.
- **A connector runtime** (Node.js, sandboxed like any other worker, §8) loads approved Activepieces pieces and calls an action's `run(context)`. `context.auth` comes from the connection service, and `propsValue` comes from the node's input mapping. A small adapter provides the rest of the context the pieces expect (`store`, `server`). The first phase-4 task is a spike proving this with two pieces.
- **MCP connectors** are MCP servers run in the same sandbox, with credentials injected per call. Their tool schemas become catalog actions only after review.
- **The catalog stays ours.** Each piece action or MCP tool we expose gets a catalog entry declaring what §11 requires: schemas, scopes, read or write, idempotency support, rate limits, approval, and error mapping. The spec refers only to catalog IDs. No framework name ever appears in an agent spec.
- **Tool integrations start from Activepieces pieces.** Where an existing piece needs a small change, we may extend it, keeping the MIT licence.
- **Additional requirements use custom MCP connectors:** capabilities no piece covers, internal or private APIs, or a better authentication flow. These are MCP servers we write, in any language, using the official open-source SDKs. They go through the same sandboxing, review and tests as everything else.
- *Example:* the Activepieces Twitter/X piece (MIT, depending on the Apache-2.0 `twitter-api-v2` library) can create tweets and replies and get the authenticated user. It has no triggers, and it connects with four pasted developer keys rather than OAuth. Posting uses the piece. Searching, mentions, DMs or a "Sign in with X" OAuth flow would be a custom MCP connector. What X allows also depends on the customer's X API access tier.
- **Each piece is licence-checked** before it's added to the catalog: the repository is MIT, but third-party code inside a piece keeps its own licence.

### 4. Enforcement

- **CI licence check for Python and JavaScript dependencies.** It fails on any licence outside the "libraries" row, using an allowlist file in the repo. Exceptions need an ADR.
- **The reference `docker compose` file is the inventory of services.** Adding a service there needs a PR that states its licence. Reviewers check it against this policy at that point, because licences change over time.
- **Quarterly licence review** of everything in the compose file and lockfiles, recorded in the CHANGELOG. This catches upstream relicensing.

## Resolved review questions

1. **Object storage:** any S3-API store, with **SeaweedFS** (Apache-2.0) in the reference setup.
2. **Logs:** **Grafana + Loki**, run unmodified as AGPL-3.0 services. OpenSearch remains the alternative.
3. **Identity:** **Keycloak**, chosen now so phase 2's local setup can use real service identities. Its configuration is detailed in phase 6.
4. **CI licence check:** added with the first phase-2 dependency, which is when new dependencies start arriving.
5. **Connectors:** **Activepieces pieces for tool integrations, and custom MCP connectors for additional requirements.** Apache Camel is considered only if an enterprise use case needs it. Nango is rejected (see *Why not Nango*).

## Consequences

- The whole system, including the hosted service, runs from this repository with no vendor account.
- We operate more services ourselves: PostgreSQL, Valkey, object storage, OpenBao, Keycloak and the observability stack. The reference compose setup and runbooks become part of the repository, and they're the main onboarding path for contributors.
- Reusing Activepieces pieces and MCP servers gives hundreds of integrations without writing them. It adds a Node.js connector runtime, plus an adapter to maintain against the pieces framework's versions. Token custody, tenant isolation and audit stay under our control, as §11 requires.
- An open-weight model path means the platform is testable end to end without any proprietary API key, which also suits CI.
- §3, §11 and §20 of the technical guide now point to this ADR.
