"""What the MCP adapter offers (ADR 0015 §3, #188): one tool per agent, and the run tools.

Everything a tool says comes from the agent's published spec, never from a model: its
schemas from the contract, its hints from the permissions, who approves from the
workflow's approval steps. So a calling app sees what the reviewer saw at publishing.
"""

from __future__ import annotations

from typing import Any

import mcp_types as types

# The run tools' names have a dot, which an agent ID can't (AGENT_ID_PATTERN): a
# tenant's agent can't take one of these names, or be mistaken for one.
GET_RUN, GET_RESULT, CANCEL_RUN, LIST_RUNS = "runs.get", "runs.result", "runs.cancel", "runs.list"
RUN_STATUSES = ["running", "waiting", "succeeded", "failed", "cancelled"]

_HANDLE = {
    "type": "object",
    "required": ["run"],
    "properties": {
        "run": {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": "The run's handle, as an agent's tool returned it.",
        }
    },
    "additionalProperties": False,
}

RUN_TOOLS: tuple[types.Tool, ...] = (
    types.Tool(
        name=GET_RUN,
        title="Check a run",
        description=(
            "A run's status: running, waiting (and on whom), succeeded, failed or "
            "cancelled, with why it ended and what it cost."
        ),
        input_schema=_HANDLE,
        annotations=types.ToolAnnotations(
            read_only_hint=True, idempotent_hint=True, open_world_hint=False
        ),
    ),
    types.Tool(
        name=GET_RESULT,
        title="Get a run's result",
        description="The result of a run that succeeded, as its agent's output schema says.",
        input_schema=_HANDLE,
        annotations=types.ToolAnnotations(
            read_only_hint=True, idempotent_hint=True, open_world_hint=False
        ),
    ),
    types.Tool(
        name=CANCEL_RUN,
        title="Cancel a run",
        description=(
            "Stop a run that hasn't finished. What it already did stays done; a step "
            "waiting for approval never happens."
        ),
        input_schema=_HANDLE,
        annotations=types.ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    types.Tool(
        name=LIST_RUNS,
        title="List runs",
        description="Your recent runs, newest first, optionally of one agent or status.",
        input_schema={
            "type": "object",
            "properties": {
                "agent": {"type": "string", "maxLength": 63},
                "status": {"type": "string", "enum": RUN_STATUSES},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(
            read_only_hint=True, idempotent_hint=True, open_world_hint=False
        ),
    ),
)


def agent_tool(agent_id: str, spec: dict[str, Any]) -> types.Tool:
    """The tool that runs this agent: its own name, schemas and hints."""
    metadata = spec.get("metadata") or {}
    contract = spec.get("contract") or {}
    permissions = spec.get("permissions") or {}
    changes = bool(permissions.get("side_effects"))
    reaches_out = changes or bool(permissions.get("connector_actions"))
    output = contract.get("output")
    return types.Tool(
        name=agent_id,
        title=metadata.get("name") or agent_id,
        description=describe(spec),
        input_schema=contract.get("input") or {"type": "object"},
        # MCP's structured content is an object: an output that isn't one goes as text.
        output_schema=output
        if isinstance(output, dict) and output.get("type") == "object"
        else None,
        annotations=types.ToolAnnotations(
            read_only_hint=not changes,
            destructive_hint=changes,
            idempotent_hint=False,  # each call is a new run
            open_world_hint=reaches_out,
        ),
    )


def describe(spec: dict[str, Any]) -> str:
    """What the agent does, then what the platform guarantees about it."""
    metadata = spec.get("metadata") or {}
    lines = [(metadata.get("description") or metadata.get("name") or "").strip()]
    approvers = sorted(
        {
            role
            for node in (spec.get("workflow") or {}).get("nodes") or ()
            if node.get("type") == "approval"
            for role in node.get("approver_roles") or ()
        }
    )
    if approvers:
        lines.append(
            f"A person with the {' or '.join(approvers)} role approves in the approvals "
            "inbox before it acts; until then the run waits."
        )
    if (spec.get("permissions") or {}).get("side_effects"):
        lines.append("It changes things outside itself.")
    else:
        lines.append("It only reads and answers.")
    lines.append(
        f"Long runs return a handle: check it with {GET_RUN}, then get the result with "
        f"{GET_RESULT}."
    )
    return "\n\n".join(line for line in lines if line)
