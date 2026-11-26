"""Stage 3, security (technical guide §6, §11, §17)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from jsonschema import Draft202012Validator

from ..catalog import PLATFORM_ACTIONS, PLATFORM_CONNECTOR, PLATFORM_VERSION, Catalog
from ..nodes import ApprovalNode, ConnectorNode, Const, ListValue
from ..spec import Access, AgentSpec
from .graph import Graph, ScopeInfo
from .issues import Collector, Issue, Stage

# Patterns for credentials that must never be embedded in a spec. Deliberately
# specific: a false positive blocks publishing, so generic words are not enough.
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("Stripe secret key", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}\b")),
    ("API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "JSON Web Token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    (
        "credential assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|passwd|access[_-]?token)\b\s*[:=]\s*['\"]?[^\s'\"]{8,}"
        ),
    ),
]

# Identity is bound by the platform, never passed as data (§5, §11, ADR 0004).
_IDENTITY_FIELDS = frozenset({"tenant_id", "connection_id", "principal_id", "api_key"})

_SCOPED_PERMISSIONS = {
    "memory.read": lambda s: s.permissions.memory in (Access.READ, Access.READ_WRITE),
    "memory.write": lambda s: s.permissions.memory is Access.READ_WRITE,
    "knowledge.read": lambda s: s.permissions.knowledge is Access.READ,
}


def _strings(value: Any, path: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k, f"{path}.{k}") if isinstance(k, str) else iter(())
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            yield from _strings(v, f"{path}[{i}]")


def check(spec: AgentSpec, graph: Graph, catalog: Catalog | None = None) -> list[Issue]:
    """`catalog`: check non-platform connectors against it. Without one, only the
    built-in platform connector is checked; publishing always passes the catalog."""
    c = Collector(Stage.SECURITY)
    granted = set(spec.permissions.connector_actions)

    # 1. No embedded secrets anywhere in the document. Nodes are scanned one by
    # one (without their nested scopes) so paths name the node, not a list index.
    sources: list[tuple[str, Any]] = [
        (key, value) for key, value in spec.model_dump(mode="json", exclude={"workflow"}).items()
    ]
    for scope in graph.scopes:
        for nid, node in scope.nodes.items():
            sources.append(
                (f"{scope.name}.{nid}", node.model_dump(mode="json", exclude={"branches", "body"}))
            )
    for prefix, value in sources:
        for path, text in _strings(value, prefix):
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(text):
                    c.error(
                        "embedded_secret",
                        path,
                        f"looks like an embedded {label}; "
                        "secrets live in the vault, never in a spec",
                    )
                    break

    # 2. Granted permissions refer to declared connector actions.
    declared = {f"{name}.{a}" for name, use in spec.connectors.items() for a in use.actions}
    for perm in sorted(granted - declared):
        c.error(
            "unknown_permission",
            "permissions.connector_actions",
            f"'{perm}' is not an action declared in connectors",
        )

    used: set[str] = set()
    for scope in graph.scopes:
        for nid, node in scope.nodes.items():
            path = f"{scope.name}.{nid}"

            # 3. Connector calls are covered by permissions and approvals.
            if isinstance(node, ConnectorNode):
                action = f"{node.connector}.{node.action}"
                used.add(action)
                if action not in granted:
                    c.error(
                        "action_not_permitted",
                        f"{path}.action",
                        f"'{action}' is not in permissions.connector_actions",
                    )
                for rule in spec.approvals:
                    if rule.connector_action == action and not _approved_before(scope, nid):
                        c.error(
                            "approval_missing",
                            path,
                            f"'{action}' requires human approval, but no approval node's "
                            "approved path always runs before this node",
                        )

            # 4. Node-level permissions are a subset of what the spec grants.
            for perm in getattr(node, "permissions", ()):
                ok = perm in granted or (
                    perm in _SCOPED_PERMISSIONS and _SCOPED_PERMISSIONS[perm](spec)
                )
                if not ok:
                    c.error(
                        "permission_not_granted", f"{path}.permissions", f"'{perm}' is not granted"
                    )

            # 5. Side effects must be allowed by the spec.
            if getattr(node, "side_effects", False) and not spec.permissions.side_effects:
                c.error(
                    "side_effects_not_permitted",
                    f"{path}.side_effects",
                    "the node has side effects but permissions.side_effects is false",
                )

            # 6. Approval nodes only use roles the matching rules allow.
            if isinstance(node, ApprovalNode):
                allowed = {r for rule in spec.approvals for r in rule.approver_roles}
                for role in node.approver_roles:
                    if spec.approvals and role not in allowed:
                        c.error(
                            "approver_role_not_allowed",
                            f"{path}.approver_roles",
                            f"role '{role}' is not an approver role in any approvals rule",
                        )

            # 7. Identity fields are never passed as workflow data.
            for attr in ("input", "output", "payload"):
                mapping = getattr(node, attr, None)
                if isinstance(mapping, dict):
                    for key in mapping:
                        if key in _IDENTITY_FIELDS:
                            c.error(
                                "identity_in_mapping",
                                f"{path}.{attr}.{key}",
                                f"'{key}' is bound by the platform from trusted context and "
                                "cannot be passed as data",
                            )

    for perm in sorted((granted & declared) - used):
        c.warning(
            "unused_permission",
            "permissions.connector_actions",
            f"'{perm}' is granted but no connector node uses it (least privilege)",
        )
    for i, rule in enumerate(spec.approvals):
        if rule.connector_action not in granted:
            c.warning(
                "approval_rule_unused",
                f"approvals[{i}]",
                f"'{rule.connector_action}' is not a granted action",
            )

    # 8. Memory and knowledge access match their configuration.
    if spec.permissions.memory is not Access.NONE and spec.memory is None:
        c.error(
            "memory_not_configured", "permissions.memory", "memory access needs a memory policy"
        )
    if spec.memory is not None and spec.permissions.memory is Access.NONE:
        c.warning("memory_unused", "memory", "a memory policy is set but memory access is none")
    if spec.permissions.knowledge is not Access.NONE and spec.knowledge is None:
        c.error(
            "knowledge_not_configured",
            "permissions.knowledge",
            "knowledge access needs a knowledge configuration",
        )

    # 9. Platform actions (memory and knowledge) match the catalog and the policy.
    _check_platform(spec, graph, c)

    # 10. Every other connector matches its reviewed catalog entry (ADR 0009 §1).
    if catalog is not None:
        _check_catalog(spec, graph, catalog, c)
    return c.issues


def _check_catalog(spec: AgentSpec, graph: Graph, catalog: Catalog, c: Collector) -> None:
    entries = {}
    for name, use in spec.connectors.items():
        if use.connector_id == PLATFORM_CONNECTOR:
            continue
        path = f"connectors.{name}"
        entry = catalog.get(use.connector_id, use.version)
        if entry is None:
            known = catalog.versions(use.connector_id)
            if known:
                c.error(
                    "unknown_catalog_version",
                    f"{path}.version",
                    f"'{use.connector_id}' has no version {use.version} in the catalog "
                    f"(it has {', '.join(known)})",
                )
            else:
                c.error(
                    "unknown_connector",
                    f"{path}.connector_id",
                    f"'{use.connector_id}' is not in the connector catalog",
                )
            continue
        entries[name] = entry
        for action in use.actions:
            if action not in entry.actions:
                c.error(
                    "unknown_catalog_action",
                    f"{path}.actions",
                    f"'{action}' is not an action of {entry.connector_id}@{entry.version} "
                    f"({', '.join(sorted(entry.actions))})",
                )
        for scope in use.scopes:
            if scope not in entry.scopes:
                c.error(
                    "unknown_scope",
                    f"{path}.scopes",
                    f"'{scope}' is not a scope of {entry.connector_id} "
                    f"({', '.join(entry.scopes) or 'it has none'})",
                )
        needed = {s for a in use.actions if a in entry.actions for s in entry.actions[a].scopes}
        for scope in sorted(needed - set(use.scopes)):
            c.error(
                "scope_missing",
                f"{path}.scopes",
                f"the declared actions need scope '{scope}'",
            )
        for action in use.actions:
            meta = entry.actions.get(action)
            if meta is not None and meta.requires_approval:
                rule = f"{name}.{action}"
                if not any(r.connector_action == rule for r in spec.approvals):
                    c.error(
                        "approval_rule_missing",
                        "approvals",
                        f"the catalog requires human approval for '{rule}'; "
                        "add an approvals rule for it",
                    )

    for scope in graph.scopes:
        for nid, node in scope.nodes.items():
            if not isinstance(node, ConnectorNode) or node.connector not in entries:
                continue
            path = f"{scope.name}.{nid}"
            meta = entries[node.connector].actions.get(node.action)
            if meta is None:
                continue  # reported above, or by the structural stage
            _check_action_input(c, path, node, meta.input_schema, "invalid_connector_input")
            if meta.writes and not node.side_effects:
                c.error(
                    "side_effects_undeclared",
                    f"{path}.side_effects",
                    f"'{node.connector}.{node.action}' writes; the node needs side_effects: true",
                )
            if not meta.writes and node.side_effects:
                c.warning(
                    "side_effects_on_read",
                    f"{path}.side_effects",
                    f"'{node.connector}.{node.action}' only reads",
                )
            policy = spec.retry_policies.get(node.retry_policy) if node.retry_policy else None
            if meta.writes and not meta.idempotent and policy and policy.max_attempts > 1:
                c.warning(
                    "retried_write_not_idempotent",
                    f"{path}.retry_policy",
                    f"'{node.connector}.{node.action}' has no provider idempotency key, so a "
                    "retry after a timeout could repeat the write",
                )


def _check_platform(spec: AgentSpec, graph: Graph, c: Collector) -> None:
    platform = {
        name for name, use in spec.connectors.items() if use.connector_id == PLATFORM_CONNECTOR
    }
    for name in sorted(platform):
        use = spec.connectors[name]
        if use.version != PLATFORM_VERSION:
            c.error(
                "unknown_catalog_version",
                f"connectors.{name}.version",
                f"the platform connector is version {PLATFORM_VERSION}",
            )
        for action in use.actions:
            if action not in PLATFORM_ACTIONS:
                c.error(
                    "unknown_platform_action",
                    f"connectors.{name}.actions",
                    f"'{action}' is not a platform action ({', '.join(sorted(PLATFORM_ACTIONS))})",
                )
    for scope in graph.scopes:
        for nid, node in scope.nodes.items():
            if not isinstance(node, ConnectorNode) or node.connector not in platform:
                continue
            path = f"{scope.name}.{nid}"
            action = PLATFORM_ACTIONS.get(node.action)
            if action is None:
                continue  # reported above, or by the structural stage
            _check_action_input(c, path, node, action.input_schema, "invalid_platform_input")
            if node.action == "knowledge.search":
                if spec.knowledge is None:
                    c.error(
                        "knowledge_not_configured",
                        path,
                        "knowledge.search needs a knowledge configuration with sources",
                    )
                if spec.permissions.knowledge is not Access.READ:
                    c.error(
                        "knowledge_not_permitted", path, "knowledge.search needs knowledge: read"
                    )
            elif node.action == "memory.read":
                if spec.memory is None:
                    c.error("memory_not_configured", path, "memory.read needs a memory policy")
                if spec.permissions.memory is Access.NONE:
                    c.error(
                        "memory_not_permitted", path, "memory.read needs memory: read or read_write"
                    )
            elif node.action == "memory.write":
                if spec.memory is None:
                    c.error("memory_not_configured", path, "memory.write needs a memory policy")
                if spec.permissions.memory is not Access.READ_WRITE:
                    c.error("memory_not_permitted", path, "memory.write needs memory: read_write")
                category = node.input.get("category")
                if (
                    isinstance(category, Const)
                    and spec.memory is not None
                    and category.const not in spec.memory.categories
                ):
                    c.error(
                        "memory_category_not_allowed",
                        f"{path}.input.category",
                        f"'{category.const}' is not in memory.categories",
                    )
            elif node.action == "files.render_pdf":
                # The template is the version's own, reviewed at publish (ADR 0019 §6):
                # from the run's data, a model could write it.
                template = node.input.get("template")
                if template is not None and not isinstance(template, Const):
                    c.error(
                        "render_template_not_reviewed",
                        f"{path}.input.template",
                        "files.render_pdf's template is written in the spec ({const: ...}), "
                        "never taken from the run's data",
                    )
            if node.side_effects:
                c.warning(
                    "platform_side_effects",
                    f"{path}.side_effects",
                    "platform actions run inside the platform; side_effects isn't needed",
                )


def _check_action_input(
    c: Collector, path: str, node: ConnectorNode, schema: dict[str, Any], code: str
) -> None:
    """Node input against the action's input schema: keys, required keys, constants."""
    properties = schema.get("properties", {})
    closed = schema.get("additionalProperties") is False
    for key in node.input:
        if closed and key not in properties:
            c.error(
                code,
                f"{path}.input.{key}",
                f"'{node.action}' takes no input '{key}' "
                f"(it takes {', '.join(properties) or 'none'})",
            )
    for key in schema.get("required", []):
        if key not in node.input:
            c.error(code, f"{path}.input", f"'{node.action}' needs input '{key}'")
    for key, value in node.input.items():
        if isinstance(value, Const) and key in properties:
            errors = list(Draft202012Validator(properties[key]).iter_errors(value.const))
            if errors:
                c.error(code, f"{path}.input.{key}", errors[0].message)
        elif isinstance(value, ListValue) and key in properties:  # ADR 0004, amended in #247
            field = properties[key]
            most = field.get("maxItems")
            if isinstance(most, int) and len(value.list) > most:
                too_many = f"{len(value.list)} items, but '{node.action}' takes at most {most}"
                c.error(code, f"{path}.input.{key}", too_many)
            items = field.get("items") if isinstance(field.get("items"), dict) else None
            for i, item in enumerate(value.list):
                if isinstance(item, Const) and items is not None:
                    errors = list(Draft202012Validator(items).iter_errors(item.const))
                    if errors:
                        c.error(code, f"{path}.input.{key}.list[{i}]", errors[0].message)


def _approved_before(scope: ScopeInfo, node_id: str) -> bool:
    """An approval node's *approved* edge is on every path to node_id."""
    current: tuple[ScopeInfo, str] | None = (scope, node_id)
    while current is not None:
        s, n = current
        for aid, a in s.nodes.items():
            if isinstance(a, ApprovalNode) and s.dominates(aid, n):
                blocked = [a.on_rejected, a.on_failure]
                if not any(t is not None and s.reaches(t, n) for t in blocked):
                    return True
        container = s.container
        current = (s.parent, container.id) if s.parent is not None and container else None
    return False
