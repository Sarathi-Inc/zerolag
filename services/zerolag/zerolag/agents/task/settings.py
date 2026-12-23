"""A task agent's task section, read from agent.yaml (the template's `Settings.task`), and the
plan snapshot each task keeps (`Settings.plan_snapshot`).

A task agent's `AgentConfig.task` holds its `TaskSpec` (filled from agent.yaml by
`config.from_files` once task builds run inside Zerolag); the steps of a running task read
everything else from the task's own snapshot, so a redeploy never changes it halfway.
"""

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from zerolag.agents.task.limits import Limits


@dataclass(frozen=True)
class TaskSpec:
    shape: Literal["research", "batch"] = "research"
    output: Literal["text", "json"] = "text"
    output_schema: dict | None = None
    limits: Limits = field(default_factory=Limits)
    concurrency: int = 3
    item_concurrency: int = 4
    summary: bool = False
    # agent.yaml `prices`: what prices a model call when the gateway doesn't say
    prices: dict | None = None


def task_spec(spec: dict[str, Any]) -> TaskSpec:
    """The task section of agent.yaml (`spec`, the whole file), checked as the template
    checks it: ValueError (a plain sentence) for limits above the ceilings or not above
    zero, a concurrency out of range, or an unknown shape or output."""
    t = spec.get("task") or {}
    limits = Limits.from_spec(t.get("limits") or {})
    limits.check_ceiling()
    concurrency = int(t.get("concurrency", 3))
    item_concurrency = int(t.get("item_concurrency", 4))
    if not 1 <= concurrency <= 10:
        raise ValueError("The agent's concurrency must be between 1 and 10.")
    if not 1 <= item_concurrency <= 8:
        raise ValueError("The agent's item concurrency must be between 1 and 8.")
    out = spec.get("output") or {}
    shape = t.get("shape", "research")
    output = t.get("output", out.get("format", "text"))
    if shape not in ("research", "batch"):
        raise ValueError("The agent's task shape must be research or batch.")
    if output not in ("text", "json"):
        raise ValueError("The agent's task output must be text or json.")
    prices = spec.get("prices")
    return TaskSpec(
        shape=shape,
        output=output,
        output_schema=out.get("schema"),
        limits=limits,
        concurrency=concurrency,
        item_concurrency=item_concurrency,
        summary=bool(t.get("summary", False)),
        prices=prices if isinstance(prices, dict) else None,
    )


def spec_of(config: Any) -> TaskSpec:
    """The config's task section; the defaults for a config without one."""
    task = getattr(config, "task", None)
    return task if isinstance(task, TaskSpec) else TaskSpec()


def plan_snapshot(config: Any, limits: Limits) -> dict[str, Any]:
    """What a task keeps from the plan when it is created, so a redeploy never changes it
    halfway (spec §6.3): prompt text, shape, tool names, limits, output and schema, whether a
    batch ends with a summary, and how many of the agent's tasks (`concurrency`) and of a
    batch's items (`item_concurrency`) run at once (admission reads them)."""
    task = spec_of(config)
    return {
        "shape": task.shape,
        "prompt": config.prompt,
        "tools": [t["name"] for t in config.tool_specs],
        "limits": asdict(limits),
        "output": task.output,
        "output_schema": task.output_schema,
        "summary": task.summary,
        "concurrency": task.concurrency,
        "item_concurrency": task.item_concurrency,
    }
