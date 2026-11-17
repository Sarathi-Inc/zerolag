"""Stage 4, operational (technical guide §6, §9): limits are present and consistent."""

from __future__ import annotations

from ..common import CanonicalError
from ..nodes import ApprovalNode, ConditionNode, ForeachNode, ModelNode, ParallelNode, WaitNode
from ..spec import AgentSpec
from .cel import CelSyntaxError, depth, parse
from .graph import Graph
from .issues import Collector, Issue, Stage


def check(spec: AgentSpec, graph: Graph) -> list[Issue]:
    c = Collector(Stage.OPERATIONAL)
    lim = spec.limits

    for scope in graph.scopes:
        if scope.depth > lim.max_nesting_depth:
            c.error(
                "nesting_too_deep",
                scope.name,
                f"nested {scope.depth} levels deep; limits.max_nesting_depth is "
                f"{lim.max_nesting_depth}",
            )
        for nid, node in scope.nodes.items():
            path = f"{scope.name}.{nid}"

            if isinstance(node, ParallelNode | ForeachNode):
                if node.max_concurrency > lim.max_parallel_nodes:
                    c.error(
                        "concurrency_over_limit",
                        f"{path}.max_concurrency",
                        f"{node.max_concurrency} exceeds limits.max_parallel_nodes "
                        f"({lim.max_parallel_nodes})",
                    )
            if isinstance(node, ForeachNode):
                if node.budget.max_cost_credits > lim.max_cost_credits:
                    c.error(
                        "budget_over_limit",
                        f"{path}.budget.max_cost_credits",
                        f"exceeds limits.max_cost_credits ({lim.max_cost_credits})",
                    )
                calls = node.budget.max_connector_calls
                if calls is not None and calls > lim.max_connector_calls:
                    c.error(
                        "budget_over_limit",
                        f"{path}.budget.max_connector_calls",
                        f"exceeds limits.max_connector_calls ({lim.max_connector_calls})",
                    )

            # Every time bound fits inside the run's wall-clock limit, including
            # durable waits and approvals (the run deadline is absolute, §9).
            for attr in ("timeout_seconds", "deadline_seconds", "expires_after_seconds"):
                value = getattr(node, attr, None)
                if value is not None and value > lim.max_duration_seconds:
                    c.error(
                        "time_over_limit",
                        f"{path}.{attr}",
                        f"{value}s exceeds limits.max_duration_seconds "
                        f"({lim.max_duration_seconds}s)",
                    )

            if isinstance(node, ModelNode) and node.max_output_tokens > lim.max_model_tokens:
                c.error(
                    "tokens_over_limit",
                    f"{path}.max_output_tokens",
                    f"exceeds limits.max_model_tokens ({lim.max_model_tokens})",
                )
            out_bytes = getattr(node, "max_output_bytes", None)
            if out_bytes is not None and out_bytes > lim.max_payload_bytes:
                c.error(
                    "payload_over_limit",
                    f"{path}.max_output_bytes",
                    f"exceeds limits.max_payload_bytes ({lim.max_payload_bytes})",
                )

            if isinstance(node, ConditionNode):
                for i, case in enumerate(node.cases):
                    cpath = f"{path}.cases[{i}].when"
                    if len(case.when) > lim.max_expression_length:
                        c.error(
                            "expression_too_long",
                            cpath,
                            f"{len(case.when)} characters; limits.max_expression_length is "
                            f"{lim.max_expression_length}",
                        )
                    try:
                        d = depth(parse(case.when))
                    except CelSyntaxError:
                        continue  # reported by the semantic stage
                    if d > lim.max_expression_depth:
                        c.error(
                            "expression_too_deep",
                            cpath,
                            f"depth {d}; limits.max_expression_depth is {lim.max_expression_depth}",
                        )

            if isinstance(node, WaitNode | ApprovalNode) and scope.depth > 0:
                c.warning(
                    "pause_inside_scope",
                    path,
                    "pausing inside a parallel branch or foreach body holds the other branches "
                    "or items open until it resumes",
                )

    for name, policy in spec.retry_policies.items():
        if policy.max_backoff_ms > lim.max_duration_seconds * 1000:
            c.error(
                "backoff_over_limit",
                f"retry_policies.{name}.max_backoff_ms",
                "a single backoff is longer than limits.max_duration_seconds",
            )
        # Retrying can't fix these: the same request fails the same way (ADR 0009 §6).
        permanent = sorted(e.value for e in policy.retryable_errors if e in PERMANENT_ERRORS)
        if permanent:
            c.error(
                "permanent_error_retried",
                f"retry_policies.{name}.retryable_errors",
                f"{', '.join(permanent)} never succeed on a retry; handle them with on_failure",
            )
    return c.issues


PERMANENT_ERRORS = frozenset(
    {
        CanonicalError.INVALID_INPUT,
        CanonicalError.NOT_AUTHENTICATED,
        CanonicalError.NOT_AUTHORIZED,
        CanonicalError.CONNECTION_REQUIRED,
        CanonicalError.APPROVAL_REQUIRED,
        CanonicalError.BUDGET_EXCEEDED,
        CanonicalError.LIMIT_REACHED,
    }
)
