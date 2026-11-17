# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Repository scaffolding: license, contribution guidelines, security policy, CI.
- Technical guide V2.1 (`docs/architecture/technical-guide-v2.1.md`).
- `agent-spec`: spec models and generated JSON Schema (ADRs 0002 to 0004).
- `agent-spec validate`: structural, semantic, security and operational validation, including a CEL checker.
- Example specs, valid and invalid, validated in CI.
- Spec schema 0.2.0: node-level `max_attempts` removed; 0.1.0 specs are upgraded on load.
- `agent-worker`: specs run as Temporal workflows, with recorded-history replay tests in CI.
- `agent-engine`: deterministic in-memory engine with journal replay, checkpoints, retries, approvals, waits, budgets and crash recovery.
- `platform-db`: versioned SQL migrations for the platform database, with checksums, an advisory lock and a checked-in schema snapshot (#74). The connector operation journal no longer creates its own table.
- Tenant isolation in PostgreSQL (ADR 0007, #75): platform roles, `tenants` and `principals`, forced row-level security on every tenant-owned table, `Database.tenant()` for tenant-scoped transactions, and cross-tenant tests. Connector operations are now tenant-owned.
- Trusted run context (#76): `RunContext` (tenant and principal) is set by the caller of `start`, stored on the run, and passed to every model, connector and emit call beside the agent's data. Idempotency keys are scoped per tenant, engines see only their own tenant's runs, Temporal runs carry the tenant ID as the `AgentTenantId` search attribute, and the operation journal records the principal.
- Agent memory data layer (#77): a tenant-owned `memories` table with owner scope, provenance, confirmation and retention; policy-checked, exactly-once writes; scoped reads; list, correct, confirm and delete for users; and `platform-db expire-memories`.
- Knowledge ingestion (#78): sources with access lists, versions and chunks (migration 0005); a durable `KnowledgeIngestion` workflow that scans with ClamAV, parses with Apache Tika and chunks with `chunker-v1`, idempotent per version and pipeline version; Tika and ClamAV in the local stack.
- Embeddings and index generations (#79): pgvector in an `extensions` schema, `index_generations` and `knowledge_embeddings` with HNSW indexes for 768 and 1,024 dimensions (migration 0006); an OpenAI-compatible embeddings client with model profiles; ingestion that embeds into the active and building generations; a `KnowledgeReindex` workflow to build a new generation beside the active one, switch to it, and roll back; Ollama in the local stack.
- Permission-filtered hybrid retrieval (#80, acceptance #28): full-text search on chunks (migration 0007); vector and keyword search merged with RRF, with access lists applied inside the query and checked again in code; citations; a keyword fallback when embeddings are unavailable.
- Memory and knowledge for agents (#81, acceptance #28): the built-in `platform` connector (`knowledge.search`, `memory.read`, `memory.write`) with catalog schemas and validation rules; stable source keys (migration 0008); `PlatformActions` in the worker, using the run's identity and the spec's policy; and the `policy-answers` example, run end to end on Temporal.
- Deletion and retention (#82): tenant deletion across Temporal, object storage and every tenant table, verified and ending in a tombstone (migration 0009); user deletion (private documents, memories, access lists, principal, write-record attribution); a retention workflow for memories, superseded and failed document versions and settled write records; `docs/operations/data-deletion.md`.
- Per-tenant payload storage (#68): tenant-scoped workflow IDs; the offloading codec files a tenant's payloads under `tenants/<tenant>/payloads/` using Temporal's serialization context, refuses references to another tenant's payloads, and keeps older shared payloads readable; payload retention.
