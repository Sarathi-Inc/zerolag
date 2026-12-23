"""The research shape's internal tools (spec §6.5; a port of the task template's
`internal_tools.py`, unchanged): offered to the model next to the plan's
tools, run in the agent itself, never metered and never counted toward the tool-call limit.

- `update_plan{items: [{text, status}]}` replaces the plan;
- `write_note{text, sources}` saves a note (2,000 characters each, 200 per task);
- `finish{report}` (text output) or `finish{result}` (JSON output, checked against the
  output schema) ends the task.

A batch item is offered only `finish{result}` (a string, or JSON as above).
"""

from dataclasses import dataclass
from typing import Any

import jsonschema

from zerolag.agents.task.store import MAX_NOTE_CHARS, NoteLimit, TaskStore

UPDATE_PLAN: dict[str, Any] = {
    "name": "update_plan",
    "description": "Replace your plan: the to-do items for this task, each with a status.",
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "maxItems": 30,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "minLength": 1, "maxLength": 300},
                        "status": {"enum": ["todo", "doing", "done"]},
                    },
                    "required": ["text", "status"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["items"],
        "additionalProperties": False,
    },
}
WRITE_NOTE: dict[str, Any] = {
    "name": "write_note",
    "description": (
        "Save something you learnt, with the URLs it came from. Older tool results are not "
        "shown again: your notes are your memory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1, "maxLength": MAX_NOTE_CHARS},
            "sources": {
                "type": "array",
                "maxItems": 20,
                "items": {"type": "string", "maxLength": 2000},
            },
        },
        "required": ["text"],
        "additionalProperties": False,
    },
}
FINISH_REPORT: dict[str, Any] = {
    "name": "finish",
    "description": (
        "End the task with your complete report: Markdown, ending with a Sources section."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"report": {"type": "string", "minLength": 1}},
        "required": ["report"],
        "additionalProperties": False,
    },
}
FINISH_ITEM: dict[str, Any] = {
    "name": "finish",
    "description": "End this item with your result for it.",
    "input_schema": {
        "type": "object",
        "properties": {"result": {"type": "string", "minLength": 1}},
        "required": ["result"],
        "additionalProperties": False,
    },
}
SPECS: list[dict[str, Any]] = [UPDATE_PLAN, WRITE_NOTE, FINISH_REPORT]
NAMES = frozenset(s["name"] for s in SPECS)

SAVED_PLAN = "The plan is saved."
SAVED_NOTE = "The note is saved."
FINISHED = "The task is finished."
NOT_MATCHING = "The result doesn't match the output schema: {detail}."


def finish_result(schema: dict[str, Any] | None) -> dict[str, Any]:
    """`finish{result}` for JSON output: the result must match the output schema."""
    return {
        "name": "finish",
        "description": "End the task with your result, as JSON matching the output schema.",
        "input_schema": {
            "type": "object",
            "properties": {"result": schema or {"type": "object"}},
            "required": ["result"],
            "additionalProperties": False,
        },
    }


def specs_for(output: str, schema: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The internal tools offered for this output: SPECS, with `finish` for JSON output."""
    if output != "json":
        return list(SPECS)
    return [UPDATE_PLAN, WRITE_NOTE, finish_result(schema)]


def item_specs(output: str, schema: dict[str, Any] | None) -> list[dict[str, Any]]:
    """A batch item's internal tools: only `finish` (no plan or notes)."""
    return [finish_result(schema) if output == "json" else FINISH_ITEM]


@dataclass(frozen=True)
class Done:
    """One internal tool call's outcome. `finished` with `result`: the task is done."""

    ok: bool
    content: str
    finished: bool = False
    result: Any = None


async def run(
    store: TaskStore,
    task_id: str,
    key: str,
    name: str,
    input: Any,
    finish_spec: dict[str, Any],
) -> Done:
    """Run an internal tool. Events it writes are keyed from `key`, so a step that runs
    again writes none twice."""
    spec = finish_spec if name == "finish" else next(s for s in SPECS if s["name"] == name)
    error = _invalid(spec["input_schema"], input)
    if error:
        if name == "finish" and "result" in spec["input_schema"]["properties"]:
            error = NOT_MATCHING.format(detail=error.rstrip("."))
        return Done(ok=False, content=error)
    if name == "update_plan":
        await store.set_plan(task_id, input["items"])
        await store.append_event(task_id, "plan", {"items": input["items"]}, key=f"{key}:plan")
        return Done(ok=True, content=SAVED_PLAN)
    if name == "write_note":
        if await store.event_seq(task_id, f"{key}:note") is not None:
            return Done(ok=True, content=SAVED_NOTE)  # saved by an earlier run of this step
        try:
            note_id = await store.add_note(task_id, input["text"], input.get("sources") or [])
        except NoteLimit as e:
            return Done(ok=False, content=str(e))
        data = {"id": note_id, "text": input["text"][:200], "sources": input.get("sources") or []}
        await store.append_event(task_id, "note", data, key=f"{key}:note")
        return Done(ok=True, content=SAVED_NOTE)
    result = input["report"] if "report" in input else input["result"]
    return Done(ok=True, content=FINISHED, finished=True, result=result)


def _invalid(schema: dict[str, Any], data: Any) -> str | None:
    """A plain sentence for the first problem with `data`, or None when it is valid."""
    errors = sorted(
        jsonschema.Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.path)
    )
    if not errors:
        return None
    first = errors[0]
    where = ".".join(str(p) for p in first.path)
    msg = first.message.rstrip(".")[:200]
    return f"{where}: {msg}." if where else f"{msg}."
