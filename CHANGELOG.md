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
