"""The builder's tools: JSON schemas for the model, and the handlers that run them.

Handlers never trust the model's input: each validates it and, on failure, returns an
error the model sees as an `is_error` tool_result.
"""

import json
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.capabilities import NOT_YET, Capabilities, capabilities
from zerolag.builder.change import is_built_agent, latest_approved
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import (
    APP_TOOLS,
    BROWSER_TOOLS,
    BUILDER_TOOLS,
    Prd,
    PrdView,
    diff_fields,
    tier_for,
)
from zerolag.connections.models import Connection
from zerolag.employees.models import Employee
from zerolag.employees.plan import EMPLOYEE, EmployeePlan
from zerolag.ids import new_id
from zerolag.knowledge.plan import list_for_builder, name_key

PLAN_MESSAGE = "Here's the plan. Have a look and approve it, or ask for changes."
WAITING_FOR_ANSWER = "Waiting for the person's answer."
WAITING_FOR_REPLY = "Shown to the person; waiting for their reply."
OUT_OF_SCOPE_OPENER = "I can't build that yet."
SUBMIT_STATES = ("conversing", "prd")
STAYS_EMPLOYEE = (
    'This is an AI employee already: keep template "employee" and change its employee '
    "settings instead."
)

TYPE_STAYS = "To change what kind of agent this is, start a new agent."
# A collaborator's turn (an agent shared with them) can't reach past the plan.
OWNER_ADDS_ONLY = "Only the agent's owner can add knowledge or apps."
# A collaborator on an AI employee (helper mode) may change its role, instructions and
# tools, but neither give it the owner's things nor touch its routines (they run unattended
# on the owner's apps), nor turn a plain agent into an employee.
EMPLOYEE_OWNER_ADDS_ONLY = "Only the agent's owner can add knowledge, apps or routines."
OWNER_MAKES_EMPLOYEES = "Only the agent's owner can turn it into an AI employee."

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


class DeclineOutOfScope(_Input):
    explanation: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "One short paragraph saying what you can't build yet. "
                f'Starts with "{OUT_OF_SCOPE_OPENER}"'
            ),
        ),
    ]
    not_yet: Annotated[
        list[Text],
        Field(
            min_length=1,
            max_length=4,
            description='The "Not yet" features the request needs, each named exactly as listed.',
        ),
    ]
    closest_version: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "One sentence offering the closest agent you can build today, ending with a "
                "question."
            ),
        ),
    ]

    @field_validator("explanation")
    @classmethod
    def _opener(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(OUT_OF_SCOPE_OPENER):
            raise ValueError(f'must start with "{OUT_OF_SCOPE_OPENER}"')
        return v

    @field_validator("closest_version")
    @classmethod
    def _question(cls, v: str) -> str:
        v = v.strip()
        if not v.endswith("?"):
            raise ValueError("must end with a question")
        return v


def _decline_schema() -> dict[str, Any]:
    schema = _schema(DeclineOutOfScope)
    schema["properties"]["not_yet"]["items"]["enum"] = [f for f, _ in NOT_YET]
    return schema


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


def _prd_schema() -> dict[str, Any]:
    schema = _schema(Prd)
    schema["properties"]["tools"]["items"]["enum"] = list(BUILDER_TOOLS)
    return schema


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
        "input_schema": _prd_schema(),
    },
    {
        "name": "list_knowledge",
        "description": (
            "List the person's company knowledge bases and this agent's own documents: names "
            "and ready-document counts only, never document text. Call it before planning an "
            "agent that answers from documents, to name bases that exist."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_connections",
        "description": (
            "List the apps the person has connected to Zerolag (like gmail or slack) and "
            "whether each one works: app names and status only. Call it before planning an AI "
            "employee, to offer only apps that are connected."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "decline_out_of_scope",
        "description": (
            "Tell the person a request needs something Zerolag can't build yet. Zerolag "
            "shows your explanation, the full list of what it can build today, the "
            '"Not yet" items you name, and your closest version. Ends your turn.'
        ),
        "input_schema": _decline_schema(),
    },
]


@dataclass
class Outcome:
    result: str
    is_error: bool = False
    ends_turn: bool = False
    invalid: bool = False  # counts toward the retry limit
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


def render_decline(d: DeclineOutOfScope, c: Capabilities) -> str:
    named = set(d.not_yet)
    return "\n".join(
        [
            d.explanation,
            "",
            "**What I can build today:**",
            f"- {c.can_build}",
            f"- {c.tools}",
            f"- {c.knowledge}",
            f"- {c.employees}",
            f"- {c.checked}",
            f"- {c.use}",
            f"- {c.history}",
            f"- Models: {', '.join(c.models)}",
            "",
            "**Not yet:**",
            *(f"- {n.feature} ({n.level})" for n in c.not_yet if n.feature in named),
            "",
            d.closest_version,
        ]
    )


def decline_out_of_scope(data: Any, *, app: Any) -> Outcome:
    try:
        d = DeclineOutOfScope.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid=True)
    c = capabilities(app.state.catalog, app.state.provider_keys)
    valid = [n.feature for n in c.not_yet]
    unknown = [f for f in d.not_yet if f not in valid]
    if unknown:
        listed = "\n".join(f"- {f}" for f in valid)
        return Outcome(
            f"Unknown not_yet items: {', '.join(unknown)}. Each item must be one of these, "
            f"written exactly:\n{listed}",
            is_error=True,
            invalid=True,
        )
    return Outcome(
        WAITING_FOR_REPLY,
        ends_turn=True,
        messages=[ui_message("assistant", render_decline(d, c))],
    )


async def latest_version(db: AsyncSession, project_id: str) -> PrdVersion | None:
    return await db.scalar(
        select(PrdVersion)
        .where(PrdVersion.project_id == project_id)
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )


async def is_employee(db: AsyncSession, project_id: str) -> bool:
    """The project is an activated AI employee (its plan can change after approval)."""
    found = await db.scalar(select(Employee.id).where(Employee.project_id == project_id))
    return found is not None


def _plan_knowledge(data: dict[str, Any] | None) -> list[str]:
    """A stored plan's company knowledge base names."""
    knowledge = (data or {}).get("knowledge")
    names = knowledge.get("companyKnowledge") if isinstance(knowledge, dict) else None
    return [n for n in names or [] if isinstance(n, str)]


def _plan_apps(data: dict[str, Any] | None) -> set[str]:
    """A stored plan's apps: an employee's granted apps."""
    employee = (data or {}).get("employee")
    apps = employee.get("apps") if isinstance(employee, dict) else None
    return {
        a["app"].strip().lower()
        for a in apps or []
        if isinstance(a, dict) and isinstance(a.get("app"), str)
    }


def _adds_owner_things(previous: dict[str, Any] | None, prd: Prd) -> bool:
    """The new plan names a company knowledge base, an app, an app tool or a browser tool the
    previous plan didn't: only the owner may give the agent those."""
    had = {name_key(n) for n in _plan_knowledge(previous)}
    names = prd.knowledge.company_knowledge if prd.knowledge else []
    if any(name_key(n) not in had for n in names):
        return True
    had_tools = set((previous or {}).get("tools") or [])
    owners = (*APP_TOOLS, *BROWSER_TOOLS)  # the owner's apps and browser sessions
    if any(t in owners and t not in had_tools for t in prd.tools):
        return True
    apps = {g.app.strip().lower() for g in prd.employee.apps} if prd.employee else set()
    return not apps <= _plan_apps(previous)


def _employee_owner_change(previous: dict[str, Any] | None, prd: Prd) -> bool:
    """The new employee plan adds or changes what only the owner may: a routine (added,
    removed or edited), a knowledge base (they attach the owner's company bases by name), an
    app, or an app's actions widened. An unreadable previous plan counts (fails closed)."""
    if prd.employee is None:
        return False
    try:
        before = EmployeePlan.model_validate((previous or {}).get("employee") or {})
    except ValidationError:
        return True
    if [r.model_dump() for r in prd.employee.routines] != [r.model_dump() for r in before.routines]:
        return True
    had_bases = {n.casefold() for n in before.knowledge_bases}
    if any(n.casefold() not in had_bases for n in prd.employee.knowledge_bases):
        return True
    had_apps = {g.app.strip().lower(): g.actions for g in before.apps}
    for grant in prd.employee.apps:
        key = grant.app.strip().lower()
        if key not in had_apps:
            return True
        allowed = had_apps[key]
        if allowed is not None and (
            grant.actions is None or not set(grant.actions) <= set(allowed)
        ):
            return True
    return False


def collaborator_refusal(previous: dict[str, Any] | None, prd: Prd, employee: bool) -> str | None:
    """Why a collaborator may not make this plan (compared with `previous`), or None."""
    if prd.template == EMPLOYEE and not employee:
        return OWNER_MAKES_EMPLOYEES
    if employee:
        if _adds_owner_things(previous, prd) or _employee_owner_change(previous, prd):
            return EMPLOYEE_OWNER_ADDS_ONLY
        return None
    if _adds_owner_things(previous, prd):
        return OWNER_ADDS_ONLY
    return None


async def submit_prd(
    data: Any, *, db: AsyncSession, project: Project, app: Any, collaborator: bool = False
) -> Outcome:
    employee = await is_employee(db, project.id)
    built = await is_built_agent(db, project)
    if (
        project.status not in SUBMIT_STATES
        and not built
        and not (employee and project.status == "ready")
    ):
        return Outcome("A plan can't be submitted now: this plan is already approved.", True)
    try:
        prd = Prd.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid=True)
    if employee and prd.template != EMPLOYEE:
        return Outcome(STAYS_EMPLOYEE, is_error=True, invalid=True)
    if built:
        approved = await latest_approved(db, project.id)
        if approved is not None and prd.template != approved.data["template"]:
            return Outcome(TYPE_STAYS, is_error=True, invalid=True)

    previous = await latest_version(db, project.id)
    if collaborator:
        refusal = collaborator_refusal(previous.data if previous else None, prd, employee)
        if refusal is not None:
            return Outcome(refusal, is_error=True)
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
            submitted_by="collaborator" if collaborator else "owner",
        )
    )
    if not built:
        project.status = "prd"
    await db.flush()
    return Outcome(
        f"Plan saved as version {version} and shown to the person. "
        "Waiting for them to approve it or ask for changes.",
        ends_turn=True,
        messages=[ui_message("assistant", PLAN_MESSAGE)],
    )


async def list_knowledge(
    data: Any, *, db: AsyncSession, project: Project, collaborator: bool = False
) -> Outcome:
    """The owner's company knowledge and this agent's own documents. A collaborator sees only
    the company bases the latest plan already names."""
    if data not in (None, {}):
        return Outcome("list_knowledge takes no input.", is_error=True)
    only = None
    if collaborator:
        latest = await latest_version(db, project.id)
        only = _plan_knowledge(latest.data if latest else None)
    listed = await list_for_builder(db, project.owner_id, project.id, only)
    return Outcome(json.dumps(listed, ensure_ascii=False))


async def unshared_names(db: AsyncSession, project: Project) -> list[str]:
    """Names of the owner's company knowledge bases and connected apps that the latest plan
    doesn't use: what a collaborator's copy of the conversation must not repeat."""
    latest = await latest_version(db, project.id)
    plan = latest.data if latest else None
    used_kb = {name_key(n) for n in _plan_knowledge(plan)}
    used_apps = _plan_apps(plan)
    listed = await list_for_builder(db, project.owner_id, project.id, None)
    names = [
        b["name"]
        for b in listed["company_knowledge"]
        if isinstance(b.get("name"), str) and name_key(b["name"]) not in used_kb
    ]
    apps = await db.scalars(select(Connection.app).where(Connection.owner_id == project.owner_id))
    names += [a for a in apps if a.strip().lower() not in used_apps]
    return [n for n in dict.fromkeys(names) if n.strip()]


async def list_connections(
    data: Any, *, db: AsyncSession, project: Project, collaborator: bool = False
) -> Outcome:
    """The owner's connected apps: app name and status in words; never ids, labels, secrets
    or config. A collaborator sees only the apps the latest plan already uses."""
    if data not in (None, {}):
        return Outcome("list_connections takes no input.", is_error=True)
    stmt = select(Connection.app, Connection.status).where(Connection.owner_id == project.owner_id)
    if collaborator:
        latest = await latest_version(db, project.id)
        stmt = stmt.where(Connection.app.in_(_plan_apps(latest.data if latest else None)))
    rows = await db.execute(stmt.order_by(Connection.created_at))
    # App and status only: a label is what the person typed, which the builder doesn't need.
    listed = [{"app": app, "status": STATUS_WORDS.get(status, RECONNECT)} for app, status in rows]
    return Outcome(json.dumps({"connections": listed}, ensure_ascii=False))


RECONNECT = "needs reconnecting"
STATUS_WORDS = {
    "active": "connected",
    "pending": "not finished connecting",
    "expired": RECONNECT,
    "error": RECONNECT,
}


async def dispatch(
    name: str,
    data: Any,
    *,
    db: AsyncSession,
    project: Project,
    app: Any,
    collaborator: bool = False,
) -> Outcome:
    """`collaborator`: the turn is a collaborator's (an agent shared with them), who can't
    see or add the owner's other knowledge bases or apps."""
    if name == "ask_question":
        return ask_question(data)
    if name == "show_summary":
        return show_summary(data)
    if name == "submit_prd":
        return await submit_prd(data, db=db, project=project, app=app, collaborator=collaborator)
    if name == "decline_out_of_scope":
        return decline_out_of_scope(data, app=app)
    if name == "list_knowledge":
        return await list_knowledge(data, db=db, project=project, collaborator=collaborator)
    if name == "list_connections":
        return await list_connections(data, db=db, project=project, collaborator=collaborator)
    return Outcome(f"There is no tool named '{name}'.", is_error=True)
