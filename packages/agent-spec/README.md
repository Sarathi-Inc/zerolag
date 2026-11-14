# agent-spec

The agent spec schema (JSON Schema and Pydantic models) and its validators. This is **phase 1** of the [build order](../../docs/architecture/technical-guide-v2.1.md#18-build-order).

Planned scope ([§6 of the technical guide](../../docs/architecture/technical-guide-v2.1.md#6-agent-spec-and-workflow-graph)):

- Top-level spec fields: `schema_version`, `id`, `version`, `contract`, `workflow`, `models`, `connectors`, `memory`, `knowledge`, `permissions`, `limits`, `retry_policies`, `approvals`, `tests`, `deploy`, `skills_used`, `artifacts`
- Workflow graph node types: `start`, `end`, `transform`, `model`, `connector`, `condition`, `parallel`, `foreach`, `approval`, `wait`, `emit`
- Four validation stages: structural, semantic, security, operational

An invalid spec cannot be packaged or published.
