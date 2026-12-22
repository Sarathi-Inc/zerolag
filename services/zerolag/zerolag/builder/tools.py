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

from zerolag.accounts.models import User
from zerolag.builder.capabilities import NOT_YET, Capabilities, capabilities
from zerolag.builder.change import is_built_agent, latest_approved
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import (
    APP_TOOLS,
    BROWSER_TOOLS,
    BUILDER_TOOLS,
    Prd,
    PrdView,
    SkillRef,
    diff_fields,
    tier_for,
)
from zerolag.connections.models import Connection
from zerolag.employees.models import Employee
from zerolag.employees.plan import EMPLOYEE, EmployeePlan
from zerolag.handoffs.members import Member
from zerolag.ids import new_id
from zerolag.knowledge.plan import list_for_builder, name_key
from zerolag.skills import library
from zerolag.teams import (
    MAX_TEAM_MEMBERS,
    NESTED_TEAM,
    OWNER_ADDS_MEMBERS,
    TASK_MEMBER,
    TOO_MANY_DRAFTS,
)
from zerolag.teams.drafts import check_team, drafts_of, drop_unnamed_drafts, usable_agents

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
DRAFT_KEY = r"^[a-z0-9-]{1,40}$"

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


class MemberPlan(_Input):
    key: Annotated[str, Field(pattern=DRAFT_KEY)]
    plan: dict[str, Any]


class ShowSummary(_Input):
    intro: Text
    # 2 to 5 points; a team's summary has one for the lead and one per member.
    items: Annotated[list[Text], Field(min_length=2, max_length=MAX_TEAM_MEMBERS + 1)]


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
            "2 to 5 points (for a team, one for the lead and one per member). Call it once, "
            "before submit_prd."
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
            "List the person's collections they can attach, each with its level (yours, "
            "company, department or shared), and this agent's own documents: names and "
            "ready-document counts only, never document text. Call it before planning an "
            "agent that answers from documents, to name collections that exist."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_skills",
        "description": (
            "List the skills the person can attach to an agent: name, a one-line description, "
            "where it came from and its latest version. Call it once before submitting a plan, "
            "and attach only the skills whose description fits the job."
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
        "name": "list_agents",
        "description": (
            "List the person's agents and AI employees that a team can reuse, one per line: "
            "id, name, kind, whether it is ready, and its job. Call it once before planning a "
            "team."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "submit_member_plan",
        "description": (
            "Submit the complete plan for one new member of a team (template chat, io or "
            "employee, never task, no team of its own) under a short key. Zerolag checks it; "
            "errors come back for you to fix. Submitting the same key again replaces that "
            "member's plan. Doesn't end your turn: name each member in the lead's team with "
            "draftKey, then submit the lead's plan with submit_prd."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "pattern": DRAFT_KEY,
                    "description": "Lowercase letters, digits and -, like fact-checker.",
                },
                # Not the plan schema again (it's long, sent on every turn): the server checks
                # the plan with the same model as submit_prd and returns errors to fix.
                "plan": {
                    "type": "object",
                    "description": "A complete plan, the same shape as submit_prd's input.",
                },
            },
            "required": ["key", "plan"],
            "additionalProperties": False,
        },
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


# The line after a decline's explanation (the capability list follows it).
DECLINE_HEADING = "**What I can build today:**"


def render_decline(d: DeclineOutOfScope, c: Capabilities) -> str:
    named = set(d.not_yet)
    return "\n".join(
        [
            d.explanation,
            "",
            DECLINE_HEADING,
            f"- {c.can_build}",
            f"- {c.tools}",
            f"- {c.knowledge}",
            f"- {c.employees}",
            f"- {c.teams}",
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


def _plan_pins(data: dict[str, Any] | None) -> dict[str, tuple[int | None, str | None]]:
    """A stored plan's pins: name -> (version, a colleague's id or None for the owner's own)."""
    refs = (data or {}).get("skills")
    return {
        r["name"]: (
            r["version"] if isinstance(r.get("version"), int) else None,
            library.pin_owner(r),
        )
        for r in refs or []
        if isinstance(r, dict) and isinstance(r.get("name"), str)
    }


def pin_owner_for(ref: SkillRef, pinned: dict[str, tuple[int | None, str | None]]) -> str | None:
    """Whose skill a plan's ref means: the owner it names; else, for a pin left unchanged
    (no version and no owner), the owner the previous plan pinned for that name; else the
    agent owner's own (None)."""
    if ref.owner_id is not None:
        return ref.owner_id
    before = pinned.get(ref.name)
    return before[1] if before is not None and ref.version is None else None


def _plan_skills(data: dict[str, Any] | None) -> list[str]:
    """A stored plan's attached skill names."""
    refs = (data or {}).get("skills")
    names = [r.get("name") for r in refs if isinstance(r, dict)] if isinstance(refs, list) else []
    return [n for n in names if isinstance(n, str)]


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
    pinned = _plan_pins(previous)
    had_pins = {(name, owner) for name, (_v, owner) in pinned.items()}
    if any((r.name, pin_owner_for(r, pinned)) not in had_pins for r in prd.skills):
        return True  # attaching a skill (or another person's of that name) is the owner's call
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


def _can_submit(project: Project, employee: bool, built: bool) -> bool:
    return project.status in SUBMIT_STATES or built or (employee and project.status == "ready")


async def _type_refusal(
    db: AsyncSession, project: Project, prd: Prd, employee: bool, built: bool
) -> Outcome | None:
    """An activated employee stays an employee; a built agent keeps its kind."""
    if employee and prd.template != EMPLOYEE:
        return Outcome(STAYS_EMPLOYEE, is_error=True, invalid=True)
    if built:
        approved = await latest_approved(db, project.id)
        if approved is not None and prd.template != approved.data["template"]:
            return Outcome(TYPE_STAYS, is_error=True, invalid=True)
    return None


def _team_agents(data: dict[str, Any] | None) -> set[str]:
    """A stored plan's reused team members (existing agents' project ids)."""
    team = (data or {}).get("team")
    members = team.get("members") if isinstance(team, dict) else None
    return {
        m["agentId"]
        for m in members or []
        if isinstance(m, dict) and isinstance(m.get("agentId"), str)
    }


async def owner_named_agents(db: AsyncSession, project_id: str) -> set[str]:
    """The reused team members the owner's latest plan for this lead names (the newest one
    the owner submitted, not one a co-editor or collaborator did): a co-editor approving the
    team may keep those; any other, a member the owner dropped since included, must be an
    agent they can edit."""
    data = await db.scalar(
        select(PrdVersion.data)
        .where(
            PrdVersion.project_id == project_id,
            (PrdVersion.submitted_by.is_(None)) | (PrdVersion.submitted_by == "owner"),
        )
        .order_by(PrdVersion.version.desc())
        .limit(1)
    )
    return _team_agents(data)


async def _skill_refusal(
    db: AsyncSession, project: Project, prd: Prd, previous: dict[str, Any] | None = None
) -> Outcome | None:
    """Every attached skill must exist for the owner at that version: their own, Zerolag's, or
    a colleague's shared with them now (`owner_id`, filled in when only one colleague shares
    a skill of that name and the owner has none). A ref without a version (or owner) keeps
    what the previous plan pinned for that name (pins are sticky: the owner updates them
    explicitly); a new name is pinned to the latest. The owner is decided first: a ref
    naming neither keeps the previous pin's (`pin_owner_for`), one with a version and no
    owner means the agent owner's own; the version carries over only for the same owner."""
    owner = project.owner_id
    pinned = _plan_pins(previous)
    for ref in prd.skills:
        if ref.owner_id == owner:
            ref.owner_id = None
            explicit_own = True
        else:
            explicit_own = False
        before = pinned.get(ref.name)
        if not explicit_own:
            ref.owner_id = pin_owner_for(ref, pinned)
        if ref.version is None and before is not None and before[1] == ref.owner_id:
            ref.version = before[0]
        if ref.owner_id is None and await library.get(db, owner, ref.name) is None:
            shared = await library.shared_named(db, owner, ref.name)
            if len(shared) > 1:
                text = (
                    f'More than one colleague shares a skill called "{ref.name}". '
                    "Set its ownerId from list_skills."
                )
                return Outcome(text, is_error=True, invalid=True)
            if shared:
                ref.owner_id = shared[0].skill.owner_id
        doc = await library.resolve(db, owner, ref.name, ref.version, ref.owner_id)
        if doc is None:
            if ref.version is not None and await library.get(db, owner, ref.name, ref.owner_id):
                text = f'There\'s no version {ref.version} of the skill "{ref.name}".'
            else:
                text = f'There\'s no skill called "{ref.name}".'
            return Outcome(text, is_error=True, invalid=True)
        ref.version = doc.version
    return None


async def _store_plan(
    db: AsyncSession,
    project: Project,
    prd: Prd,
    previous: PrdVersion | None,
    app: Any,
    collaborator: bool,
    editor: User | None = None,
) -> int:
    """Adds the plan as the project's next version; returns its number. The caller commits.
    Who made it is kept: a co-editor's (`editor`) plan is theirs to put live, an outside
    collaborator's waits for the owner."""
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
            submitted_by=_submitter(collaborator, editor),
        )
    )
    return version


def _submitter(collaborator: bool, editor: User | None) -> str:
    if editor is not None:
        return "editor"
    return "collaborator" if collaborator else "owner"


async def submit_prd(
    data: Any,
    *,
    db: AsyncSession,
    project: Project,
    app: Any,
    collaborator: bool = False,
    reach: set[str] | None = None,
    editor: User | None = None,
) -> Outcome:
    """`editor`: a co-editor's turn (with `collaborator`): a team may keep its members and add
    only agents the co-editor can edit themselves, never the owner's other agents."""
    employee = await is_employee(db, project.id)
    built = await is_built_agent(db, project)
    if not _can_submit(project, employee, built):
        return Outcome("A plan can't be submitted now: this plan is already approved.", True)
    try:
        prd = Prd.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid=True)
    if (refused := await _type_refusal(db, project, prd, employee, built)) is not None:
        return refused
    # a drafted team member, changed in its own chat, stays a member
    if project.team_lead_id is not None and (refused := _member_refusal(prd)) is not None:
        return refused

    previous = await latest_version(db, project.id)
    had = _team_agents(previous.data if previous else None)
    if collaborator:
        refusal = None
        # an outside collaborator adds none of the owner's other agents; a co-editor only
        # agents they can edit themselves (`check_team`, below)
        if (
            prd.team is not None
            and editor is None
            and any(m.agent_id is not None and m.agent_id not in had for m in prd.team.members)
        ):
            refusal = OWNER_ADDS_MEMBERS
        refusal = refusal or collaborator_refusal(
            previous.data if previous else None, prd, employee
        )
        if refusal is not None:
            return Outcome(refusal, is_error=True)
    if (
        refused := await _skill_refusal(db, project, prd, previous.data if previous else None)
    ) is not None:
        return refused
    if prd.team is not None:
        problem = await check_team(
            db, project.owner_id, project.id, prd.team, reach, editor=editor, kept=had
        )
        if problem is not None:
            return Outcome(problem, is_error=True, invalid=True)
    version = await _store_plan(db, project, prd, previous, app, collaborator, editor)
    if not built:
        project.status = "prd"
    await drop_unnamed_drafts(db, project.id, prd.team)
    await db.flush()
    return Outcome(
        f"Plan saved as version {version} and shown to the person. "
        "Waiting for them to approve it or ask for changes.",
        ends_turn=True,
        messages=[ui_message("assistant", PLAN_MESSAGE)],
    )


def _member_refusal(prd: Prd) -> Outcome | None:
    """A team member's plan: chat, io or employee, and no team of its own."""
    if prd.template == "task":
        return Outcome(TASK_MEMBER, is_error=True, invalid=True)
    if prd.team is not None:
        return Outcome(NESTED_TEAM, is_error=True, invalid=True)
    return None


async def submit_member_plan(
    data: Any,
    *,
    db: AsyncSession,
    project: Project,
    app: Any,
    collaborator: bool = False,
    editor: User | None = None,
) -> Outcome:
    """Drafts (or redrafts) one new member of this lead's team in its own child project, under
    `key`. The plan is shown with the lead's plan; the turn goes on."""
    if project.team_lead_id is not None:  # a drafted member can't have members of its own
        return Outcome(NESTED_TEAM, is_error=True, invalid=True)
    if await is_built_agent(db, project):  # a built chat, io or task agent can't lead a team
        return Outcome(TYPE_STAYS, is_error=True, invalid=True)
    if not _can_submit(project, await is_employee(db, project.id), False):
        return Outcome("A plan can't be submitted now: this plan is already approved.", True)
    try:
        member = MemberPlan.model_validate(data)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid=True)
    try:
        prd = Prd.model_validate(member.plan)
    except ValidationError as exc:
        return Outcome(_errors(exc), is_error=True, invalid=True)
    if (refused := _member_refusal(prd)) is not None:
        return refused

    drafts = await drafts_of(db, project.id)
    child = drafts.get(member.key)
    if child is None and len(drafts) >= MAX_TEAM_MEMBERS:  # a turn can't leave more linked drafts
        return Outcome(TOO_MANY_DRAFTS, is_error=True, invalid=True)
    child_employee = child is not None and await is_employee(db, child.id)
    child_built = child is not None and await is_built_agent(db, child)
    previous = await latest_version(db, child.id) if child is not None else None
    if child is not None:
        if not _can_submit(child, child_employee, child_built):
            return Outcome(f"The team member '{member.key}' can't be changed now.", True)
        refused = await _type_refusal(db, child, prd, child_employee, child_built)
        if refused is not None:
            return refused
    if collaborator:
        refusal = collaborator_refusal(previous.data if previous else None, prd, child_employee)
        if refusal is not None:
            return Outcome(refusal, is_error=True)
    if (
        refused := await _skill_refusal(
            db, child or project, prd, previous.data if previous else None
        )
    ) is not None:
        return refused
    if child is None:
        child = Project(
            owner_id=project.owner_id,
            team_lead_id=project.id,
            team_key=member.key,
            kind="agent",
            title=prd.name,
            prompt=prd.job,
            status="prd",
        )
        db.add(child)
        await db.flush()
    version = await _store_plan(db, child, prd, previous, app, collaborator, editor)
    if not child_built and not child_employee:
        child.status = "prd"
        child.title = prd.name
    await db.flush()
    return Outcome(
        f"Team member '{member.key}' planned (version {version}). Name it in the lead's team "
        f'with draftKey "{member.key}".'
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


async def list_skills(
    data: Any,
    *,
    db: AsyncSession,
    project: Project,
    collaborator: bool = False,
    editor: User | None = None,
) -> Outcome:
    """The owner's skills, Zerolag's and those colleagues share with the owner (with the
    colleague's email and `ownerId`): name, description, source and latest version; never
    the skill text. A collaborator sees only the skills the latest plan already attaches; an
    outside collaborator (helper mode: a collaborator who isn't a co-editor, `editor`) is
    never told the colleague's email."""
    if data not in (None, {}):
        return Outcome("list_skills takes no input.", is_error=True)
    only = None
    if collaborator:
        latest = await latest_version(db, project.id)
        only = set(_plan_skills(latest.data if latest else None))
    listed = []
    for entry in await library.visible(db, project.owner_id):
        if only is not None and entry.name not in only:
            continue
        by = entry.skill.owner_id if entry.shared else None
        doc = await library.resolve(db, project.owner_id, entry.name, None, by)
        if doc is not None:
            row = {
                "name": doc.name,
                "description": doc.description,
                "source": doc.source,
                "version": doc.version,
            }
            if by is not None:
                outside = collaborator and editor is None
                row |= {"ownerId": by} if outside else {"sharedBy": entry.shared_by, "ownerId": by}
            listed.append(row)
    return Outcome(json.dumps(listed, ensure_ascii=False))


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


async def list_agents(
    data: Any,
    *,
    db: AsyncSession,
    project: Project,
    collaborator: bool = False,
    reach: set[str] | None = None,
) -> Outcome:
    """The owner's agents a team can reuse, one per line. A collaborator sees only the ones
    the latest plan's team already names; a personal token's turn only those in its `reach`."""
    if data not in (None, {}):
        return Outcome("list_agents takes no input.", is_error=True)
    found = await usable_agents(db, project.owner_id, project.id, reach)
    if collaborator:
        latest = await latest_version(db, project.id)
        named = _team_agents(latest.data if latest else None)
        found = [m for m in found if m.project_id in named]
    if not found:
        return Outcome(NO_AGENTS)
    return Outcome("\n".join(_agent_line(m) for m in found))


NO_AGENTS = "You have no agents yet."


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _agent_line(m: Member) -> str:
    kind = "AI employee" if m.kind == "employee" else "agent"
    if m.ready:
        ready = "ready"
    else:
        ready = "not active" if m.kind == "employee" else "not deployed yet"
    return f"{m.project_id} — {_one_line(m.name)} ({kind}, {ready}): {_one_line(m.job)}"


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
    reach: set[str] | None = None,
    editor: User | None = None,
) -> Outcome:
    """`collaborator`: the turn is a collaborator's or a co-editor's (an agent shared with
    them), who can't see or add the owner's other knowledge bases or apps. `reach`: the agents
    a personal token's turn may see and put in a team (None: every agent, as in the Studio).
    `editor`: the co-editor whose turn it is (their plans are theirs to put live; a team adds
    only agents they can edit)."""
    if name == "ask_question":
        return ask_question(data)
    if name == "show_summary":
        return show_summary(data)
    if name == "submit_prd":
        return await submit_prd(
            data,
            db=db,
            project=project,
            app=app,
            collaborator=collaborator,
            reach=reach,
            editor=editor,
        )
    if name == "decline_out_of_scope":
        return decline_out_of_scope(data, app=app)
    if name == "list_knowledge":
        return await list_knowledge(data, db=db, project=project, collaborator=collaborator)
    if name == "list_skills":
        return await list_skills(
            data, db=db, project=project, collaborator=collaborator, editor=editor
        )
    if name == "list_connections":
        return await list_connections(data, db=db, project=project, collaborator=collaborator)
    if name == "list_agents":
        return await list_agents(
            data, db=db, project=project, collaborator=collaborator, reach=reach
        )
    if name == "submit_member_plan":
        return await submit_member_plan(
            data, db=db, project=project, app=app, collaborator=collaborator, editor=editor
        )
    return Outcome(f"There is no tool named '{name}'.", is_error=True)
