"""The builder's tools: JSON schemas for the model, and the handlers that run them.

Handlers never trust the model's input: each validates it and, on failure, returns an
error the model sees as an `is_error` tool_result.
"""

from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import Prd, PrdView, diff_fields, tier_for
from zerolag.ids import new_id

PLAN_MESSAGE = "Here's the plan. Have a look and approve it, or ask for changes."
WAITING_FOR_ANSWER = "Waiting for the person's answer."
SUBMIT_STATES = ("conversing", "prd")

Text = Annotated[str, Field(min_length=1)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Option(_Input):
    id: Text
    label: Text


class AskQuestion(_Input):
    question: Text
    options: Annotated[list[Option], Field(min_length=2, max_length=4)]
    allow_other: bool


class ShowSummary(_Input):
    intro: Text
    items: Annotated[list[Text], Field(min_length=2, max_length=5)]


def _inline(schema: dict[str, Any]) -> dict[str, Any]:
    """A pydantic schema with $refs inlined and titles dropped, for a tool input_schema."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("title", "$defs")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    return _inline(model.model_json_schema(by_alias=True))


TOOLS: list[dict[str, Any]] = [
    {
        "name": "ask_question",
        "description": (
            "Ask the person one question, with 2 to 4 clickable options. "
            "Ends your turn until they answer."
        ),
        "input_schema": _schema(AskQuestion),
    },
    {
        "name": "show_summary",
        "description": (
            "Show the person a short summary of what you understood: an intro line and "
            "2 to 5 points. Call it once, before submit_prd."
        ),
        "input_schema": _schema(ShowSummary),
    },
    {
        "name": "submit_prd",
        "description": (
            "Submit the complete plan for the agent. Zerolag checks it; errors come back "
            "for you to fix. A valid plan is shown to the person for approval and ends "
            "your turn."
        ),
        "input_schema": _schema(Prd),
    },
]


@dataclass
class Outcome:
    result: str
    is_error: bool = False
    ends_turn: bool = False
    invalid_prd: bool = False
    messages: list[dict[str, Any]] = field(default_factory=list)


def ui_message(role: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"id": new_id("msg"), "role": role, "text": text, **extra}


def _errors(exc: ValidationError) -> str:
    lines = [
        f"- {'.'.join(str(p) for p in e['loc']) or '(input)'}: {e['msg']}" for e in exc.errors()
    ]
    return "The input was not valid. Fix these and call the tool again:\n" + "\n".join(lines)


def ask_question(data: Any) -> Outcome:
    try:
        q = AskQuestion.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True)
    question = {
        "id": new_id("q"),
        "text": q.question,
        "options": [o.model_dump() for o in q.options],
        "allowOther": q.allow_other,
    }
    return Outcome(
        WAITING_FOR_ANSWER,
        ends_turn=True,
        messages=[ui_message("assistant", "", question=question)],
    )


def show_summary(data: Any) -> Outcome:
    try:
        s = ShowSummary.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True)
    return Outcome("shown", messages=[ui_message("assistant", s.intro, checklist=s.items)])


async def latest_version(db: AsyncSession, project_id: str) -> PrdVersion | None:
    return await db.scalar(
        select(PrdVersion)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )


async def submit_prd(data: Any, *, db: AsyncSession, project: Project, app: Any) -> Outcome:
    if project.status not in SUBMIT_STATES:
        return Outcome("A plan can't be submitted now: this plan is already approved.", True)
    try:
        prd = Prd.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid_prd=True)

    previous = await latest_version(db, project.id)
    version = (previous.version if previous else 0) + 1
    changed = diff_fields(PrdView.model_validate(previous.data), prd) if previous else []
    tier = tier_for(prd, app.state.catalog, app.state.provider_keys)
    view = PrdView(
        **prd.model_dump(by_alias=False), model_tier=tier, version=version, changed=changed
    )
    db.add(
        PrdVersion(
            project_id=project.id,
            owner_id=project.owner_id,
            version=version,
            data=view.model_dump(by_alias=True, mode="json"),
        )
    )
    project.status = "prd"
    await db.flush()
    return Outcome(
        f"Plan saved as version {version} and shown to the person. "
        "Waiting for them to approve it or ask for changes.",
        ends_turn=True,
        messages=[ui_message("assistant", PLAN_MESSAGE)],
    )


async def dispatch(
    name: str, data: Any, *, db: AsyncSession, project: Project, app: Any
) -> Outcome:
    if name == "ask_question":
        return ask_question(data)
    if name == "show_summary":
        return show_summary(data)
    if name == "submit_prd":
        return await submit_prd(data, db=db, project=project, app=app)
    return Outcome(f"There is no tool named '{name}'.", is_error=True)
