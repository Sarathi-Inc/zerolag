# 0006. Open-source dependency choices

- Status: proposed
- Date: 2026-11-14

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
| Object storage (§12) | S3-compatible service | **Any S3-API store; reference setup uses SeaweedFS** | Apache-2.0 | Code uses the S3 API only. Ceph RGW (LGPL) and Garage (AGPL-3.0) are equally acceptable. Tests use an in-process S3 fake. |
| Secrets and credential custody (§11, §17) | Managed cloud secrets service or Vault | **OpenBao** | MPL-2.0 | Linux Foundation fork of Vault. HashiCorp Vault moved to the BSL in 2023 and is not allowed. Also holds payload-codec keys (ADR 0005). |
| Identity provider for users and service accounts (§14, §17) | not specified | **Keycloak** | Apache-2.0 | OIDC and OAuth 2.0 for platform users and service identities. The gateway verifies tokens; Keycloak never authorises agent actions by itself. |
| Connector layer (§11) | Evaluate Composio, Nango or Arcade | **Our own connector framework** behind the internal connector interface | Apache-2.0 (this repo) | Tokens are stored in OpenBao by the connection service. A vendor may be added later only if its self-hosted edition meets this policy. Several connector vendors use source-available licences, so each must be checked. |
| Model proxy (§14) | Custom provider adapter service | Custom (this repo) | Apache-2.0 | Must support at least one **open-weight model server** through an OpenAI-compatible API, for example vLLM (Apache-2.0) or Ollama (MIT). Proprietary model APIs are optional adapters. |
| Package registry (§8, §15) | Signed registry | **CNCF Distribution** (reference), Harbor (optional) | Apache-2.0 | Any OCI-compliant registry works. |
| Package signing and supply chain (§7, §16) | not specified | **Sigstore cosign** (signing), **Syft** (SBOM), **Trivy** (scanning) | Apache-2.0 | Signatures are verified before execution (acceptance criterion #36). Keyless signing must not depend on a public service for self-hosters: key-based signing with keys in OpenBao is the default. |
| Sandbox isolation (§8) | Evaluate gVisor; microVM later | **gVisor** first, **Firecracker** for the higher tier | Apache-2.0 | As in the guide. The release gate records the chosen tier. |
| Egress proxy (§8) | not specified | **Envoy** | Apache-2.0 | Allowlisting, SSRF and DNS-rebinding checks happen in our policy layer around it. |
| Observability (§17) | OpenTelemetry-compatible stack | **OpenTelemetry Collector**, **Prometheus**, **Jaeger**; **Grafana** and **Loki** for dashboards and logs | Apache-2.0; Grafana and Loki are AGPL-3.0 | Grafana and Loki run as unmodified services, as the policy allows. OpenSearch (Apache-2.0) is the alternative for logs. |
| Container runtime and hosting (§15, §20) | Managed container platform | **Docker** hosts with `docker compose` (reference); Kubernetes later | Apache-2.0 | Matches ADR 0005. |
| Builder UI, platform API, validation (§20) | Next.js, FastAPI, JSON Schema + Pydantic | Unchanged | MIT | Already compliant |

### 3. Enforcement

- **CI licence check for Python and JavaScript dependencies.** It fails on any licence outside the "libraries" row, using an allowlist file in the repo. Exceptions need an ADR.
- **The reference `docker compose` file is the inventory of services.** Adding a service there needs a PR that states its licence. Reviewers check it against this policy at that point, because licences change over time.
- **Quarterly licence review** of everything in the compose file and lockfiles, recorded in the CHANGELOG. This catches upstream relicensing.

## Open questions for review

1. **Object storage reference:** SeaweedFS (Apache-2.0, proposed) or Garage (AGPL-3.0, smaller and simpler to run)? MinIO is left out of the reference setup: it is AGPL, but its community edition has been reduced recently, so check its current state if you prefer it.
2. **Logs:** Loki with Grafana (AGPL-3.0, proposed), or OpenSearch (Apache-2.0)?
3. **Identity provider:** Keycloak (proposed), or defer until phase 6 (gateway and identity) and decide then?
4. **CI licence check:** add it now as part of this ADR's PR, or with the first new dependency in phase 2?

## Consequences

- The whole system, including the hosted service, runs from this repository with no vendor account.
- We operate more services ourselves: PostgreSQL, Valkey, object storage, OpenBao, Keycloak and the observability stack. The reference compose setup and runbooks become part of the repository, and they're the main onboarding path for contributors.
- Building our own connector framework costs more up front than adopting a vendor. It also keeps token custody, tenant isolation and audit fully under our control, which §11 requires anyway.
- An open-weight model path means the platform is testable end to end without any proprietary API key, which also suits CI.
- §3 and §20 of the technical guide are updated to point to this ADR once it's accepted.
