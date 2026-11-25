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

# What an agent's call answers with: never failed or cancelled, which are error results.
CALL_STATUSES = ["succeeded", "running", "waiting", "needs_reconciliation"]


def result_schema(output: Any, *, chat: bool = False) -> dict[str, Any]:
    """The envelope every agent tool returns, finished or not, so every answer matches
    the declared output schema (a client rejects one that doesn't): the run's handle and
    status, with the agent's own output once it succeeded. A chat agent's also names its
    conversation, to pass back."""
    schema = _envelope(output)
    if chat:
        schema["properties"]["conversation"] = {
            "type": "string",
            "description": "The conversation: pass it back to continue it.",
        }
    return schema


def _envelope(output: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["run", "status"],
        "properties": {
            "run": {"type": "string", "description": "The run's handle."},
            "status": {"type": "string", "enum": CALL_STATUSES},
            "output": output if isinstance(output, dict) else {},
            "waiting_on": {"type": "string", "description": "What the run is waiting for."},
            "check_with": {"type": "string", "description": "The tool to check it with."},
        },
        "additionalProperties": False,
    }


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
        description=(
            "A run's result. It waits for an unfinished run, up to a while, then answers "
            "with the result or what the run is still waiting on: call it again until it's "
            "done."
        ),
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
    chat = bool(spec.get("chat"))
    input_schema = contract.get("input") or {"type": "object"}
    if chat:  # ADR 0020 §5: the conversation to continue, if any
        conversation = {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": "The conversation this continues, as an earlier call returned "
            "it. Leave it out to start one.",
        }
        properties = {**(input_schema.get("properties") or {}), "conversation": conversation}
        input_schema = {**input_schema, "properties": properties}
    return types.Tool(
        name=agent_id,
        title=metadata.get("name") or agent_id,
        description=describe(spec),
        input_schema=input_schema,
        output_schema=result_schema(contract.get("output"), chat=chat),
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
    if spec.get("chat"):
        lines.append(
            "It's a conversation: its answer includes `conversation`. To continue, pass it "
            "back in the next call, with your next `message`; it remembers what was said."
        )
    if (spec.get("permissions") or {}).get("side_effects"):
        lines.append("It changes things outside itself.")
    else:
        lines.append("It only reads and answers.")
    lines.append(
        f"It answers with the run's handle and status; once it succeeded, its result is in "
        f"`output`. A run still going says what it's waiting on: get its result with "
        f"{GET_RESULT}, which waits for it; {GET_RUN} shows its status at once."
    )
    return "\n\n".join(line for line in lines if line)
