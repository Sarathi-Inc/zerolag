"""An agent's version read into one config: what the skeleton's settings.py and runs.py read
from the rendered package (agent.yaml, prompt.md, memory.json, skills/)."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml

from zerolag.agents.task.settings import TaskSpec, task_spec
from zerolag.runtime import images

# The kinds of agent whose packages run inside Zerolag (`from_files` reads them).
NATIVE_TEMPLATES = ("chat", "io", "task")
# The kinds whose build checks (and `versions.runs.runtime_of`) take the native path: every
# kind, since plan 2 (task agents too: `generate.runner.run_task_cases`).
ROUTED_NATIVE = ("chat", "io", "task")
# The kinds whose Try sessions run inside Zerolag: every kind, since plan 2 (task agents too).
TRIED_NATIVE = ("chat", "io", "task")
# The kinds deployed inside Zerolag: every kind, since plan 2 (task agents too).
DEPLOYED_NATIVE = ("chat", "io", "task")
CACHE_SIZE = 256


@dataclass(frozen=True)
class AgentConfig:
    template: Literal["chat", "io", "task"]
    name: str
    model: str
    prompt: str
    tool_specs: tuple[dict, ...]
    output_format: Literal["text", "json"]
    output_schema: dict | None
    memory: dict | None
    skills: Mapping[str, str]
    plan_version: int | None
    job: str = ""
    rules: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    tone: str = ""
    skill_index: tuple[dict, ...] = field(
        default=()
    )  # agent.yaml `skills`: name, description, version
    # A task agent's task section, from agent.yaml; None for chat and io.
    task: TaskSpec | None = None


def is_native_template(template: str) -> bool:
    """Whether builds of this kind are checked inside Zerolag (Try: `tried_natively`)."""
    return template in ROUTED_NATIVE


def tried_natively(template: str) -> bool:
    """Whether builds of this kind are tried (the Try tab's sessions) inside Zerolag."""
    return template in TRIED_NATIVE


def deploys_natively(template: str) -> bool:
    """Whether builds of this kind are deployed inside Zerolag (no container)."""
    return template in DEPLOYED_NATIVE


def from_files(files: Mapping[str, str]) -> AgentConfig:
    try:
        spec = yaml.safe_load(files["agent.yaml"])
        prompt = files["prompt.md"]
    except (KeyError, yaml.YAMLError):
        raise ValueError("This agent's package can't be read.") from None
    if not isinstance(spec, dict):
        raise ValueError("This agent's package can't be read.")  # noqa: TRY004
    template = str(spec.get("template") or "").split("@")[0]
    if template not in NATIVE_TEMPLATES:
        raise ValueError("This kind of agent doesn't run inside Zerolag.")
    # A task section out of bounds says what is wrong, as the template's settings did.
    try:
        task = task_spec(spec) if template == "task" else None
    except (TypeError, AttributeError, KeyError):  # task_spec's own are plain sentences
        raise ValueError("This agent's package can't be read.") from None
    try:
        memory = json.loads(files["memory.json"]) if "memory.json" in files else None
    except ValueError:
        raise ValueError("This agent's package can't be read.") from None
    if not isinstance(memory, dict):
        memory = None
    output = spec.get("output") or {}
    json_out = output.get("format") == "json"
    schema = output.get("schema")
    version = spec.get("plan_version")
    try:
        return AgentConfig(
            template=template,  # type: ignore[arg-type]
            name=str(spec["name"]),
            model=str(spec["model"]),
            prompt=prompt,
            tool_specs=tuple(spec.get("tools") or ()),
            output_format="json" if json_out else "text",
            output_schema=schema if json_out and isinstance(schema, dict) else None,
            memory=memory,
            skills={p: t for p, t in files.items() if p.startswith("skills/")},
            plan_version=int(version) if version is not None else None,
            job=str(spec.get("job") or ""),
            rules=tuple(spec.get("rules") or ()),
            out_of_scope=tuple(spec.get("out_of_scope") or ()),
            tone=str(spec.get("tone") or ""),
            skill_index=tuple(spec.get("skills") or ()),
            task=task,
        )
    except (KeyError, TypeError, ValueError):
        raise ValueError("This agent's package can't be read.") from None


async def for_build(app: Any, build_id: str) -> AgentConfig:
    cache: dict[str, AgentConfig] = app.state.__dict__.setdefault("agent_configs", {})
    if build_id in cache:
        return cache[build_id]
    async with app.state.sessionmaker() as db:
        files = await images.package_files(db, build_id)
    config = from_files(files)
    cache[build_id] = config
    while len(cache) > CACHE_SIZE:
        del cache[next(iter(cache))]
    return config
