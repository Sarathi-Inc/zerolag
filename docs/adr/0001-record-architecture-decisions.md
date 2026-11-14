# 0001. Record architecture decisions

- Status: accepted
- Date: 2026-11-14

## Context

The [technical guide (V2.1)](../architecture/technical-guide-v2.1.md) sets many V1 defaults (§3 and §20) and explicitly leaves seventeen decisions open. Contributors need a lightweight, reviewable way to settle those decisions and to record why each one was made.

## Decision

We record significant or hard-to-reverse decisions as Architecture Decision Records in `docs/adr/`, numbered sequentially and based on [`0000-template.md`](0000-template.md). Each ADR is proposed and discussed through a pull request.

The technical guide remains the baseline. An accepted ADR that changes the baseline also updates the guide, or is linked from it.

## Consequences

- Open decisions from §20 of the guide, such as the first five connectors, the worker isolation tier and the join representation, are resolved through ADRs.
- Accepted ADRs are not edited. They are superseded by new ones.
