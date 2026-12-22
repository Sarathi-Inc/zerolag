from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel

from zerolag.employees.plan import EmployeePlan
from zerolag.generate.schema import vet_schema
from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.router import Complexity as RouterComplexity
from zerolag.models_catalog.router import pick_tier
from zerolag.models_catalog.routing import configured_providers
from zerolag.teams import (
    MAX_NEW_MEMBERS,
    MAX_TEAM_MEMBERS,
    TEAM_NEEDS_EMPLOYEE,
    TOO_MANY_MEMBERS,
    TOO_MANY_NEW,
)


class _Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, alias_generator=to_camel, serialize_by_alias=True
    )


Text = Annotated[str, Field(min_length=1)]

# The built-in tools a plan may give its agent (the tool registry's names; a test keeps the
# two in step), each in the plain words the plan shows.
TOOL_WORDS: dict[str, str] = {
    "web_search": "Search the web",
    "read_page": "Read web pages",
    "fetch_json": "Fetch public data",
    "calculator": "Calculate exactly",
    "datetime_now": "Know today's date and time zones",
    "knowledge_search": "Search its documents",
    "apps_list": "See the apps connected",
    "app_actions": "See what an app can do",
    "app_run": "Use connected apps",
    "app_propose": "Propose app actions for approval",
    "approval_status": "Check an approval",
    "browser_task": "Do a job in a web browser",
    "browser_status": "Check a browser job",
}
ToolName = Literal[
    "web_search",
    "read_page",
    "fetch_json",
    "calculator",
    "datetime_now",
    "knowledge_search",
    "apps_list",
    "app_actions",
    "app_run",
    "app_propose",
    "approval_status",
    "browser_task",
    "browser_status",
]


# The app tools exist for the tool gateway, but nothing grants an agent app access until a later
# plan, so the builder neither lists nor offers them yet.
APP_TOOLS: tuple[str, ...] = (
    "apps_list",
    "app_actions",
    "app_run",
    "app_propose",
    "approval_status",
)
# Browser tools likewise: the gateway serves them, the builder doesn't offer them yet (its
# prompt stays unchanged).
BROWSER_TOOLS: tuple[str, ...] = ("browser_task", "browser_status")
BUILDER_TOOLS: tuple[str, ...] = tuple(
    t for t in TOOL_WORDS if t not in APP_TOOLS and t not in BROWSER_TOOLS
)


def tool_words(tools: list[str]) -> list[str]:
    return [TOOL_WORDS[t] for t in tools]


class TaskLimits(_Strict):
    time_minutes: Annotated[int, Field(ge=1, le=240)] = 30
    tool_calls: Annotated[int, Field(ge=1, le=1000)] = 150
    cost_usd: Annotated[float, Field(ge=0.01, le=20.0)] = 2.0


class TaskPlan(_Strict):
    """A long-running agent's job settings."""

    shape: Literal["research", "batch"]
    limits: TaskLimits = Field(default_factory=TaskLimits)
    concurrency: Annotated[int, Field(ge=1, le=10)] = 3
    item_concurrency: Annotated[int, Field(ge=1, le=8)] = 4
    summary: bool = False

    @model_validator(mode="after")
    def _summary_is_for_batches(self) -> "TaskPlan":
        if self.summary and self.shape != "batch":
            raise ValueError("Only a batch task can end with a summary.")
        return self


def task_words(plan: TaskPlan) -> list[str]:
    first = (
        "Works on long tasks: research, writes a report"
        if plan.shape == "research"
        else f"Works through a list, one item at a time (up to {plan.item_concurrency} at once)"
    )
    limits = plan.limits
    words = [
        first,
        (
            f"Stops after {limits.time_minutes} minutes, {limits.tool_calls} searches/reads "
            f"or ${limits.cost_usd:.2f}, whichever comes first"
        ),
        "Tells you when it's done (webhook)",
    ]
    if plan.summary:
        words.append("Ends with one short summary of all the items")
    return words


MAX_COMPANY_KNOWLEDGE = 10


class KnowledgePlan(_Strict):
    """Where a knowledge agent's answers come from. `company_knowledge` holds company
    knowledge base names; a build connects the ones that exist (a missing name is shown as
    missing, never an error). Document text never goes in the plan."""

    own_documents: bool
    company_knowledge: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=120)]],
        Field(max_length=MAX_COMPANY_KNOWLEDGE),
    ] = Field(default_factory=list)
    purpose: Text
    must_cite: bool = True

    @field_validator("company_knowledge")
    @classmethod
    def _unique_names(cls, names: list[str]) -> list[str]:
        names = [n.strip() for n in names]
        if any(not n for n in names):
            raise ValueError("a knowledge base name can't be blank")
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError("each knowledge base can be listed only once")
        return names

    @model_validator(mode="after")
    def _has_a_source(self) -> "KnowledgePlan":
        if not self.own_documents and not self.company_knowledge:
            raise ValueError(
                "A knowledge agent needs its own documents or at least one company knowledge base."
            )
        return self


def knowledge_words(plan: KnowledgePlan) -> list[str]:
    words = [
        "Answers from its own documents (add them in its Setup tab)"
        if plan.own_documents
        else "No documents of its own"
    ]
    if plan.company_knowledge:
        words.append("Company knowledge: " + ", ".join(plan.company_knowledge))
    if plan.must_cite:
        words.append("Cites the document and page for each answer")
    return words


MAX_MEMORY_KINDS = 6


class MemoryPlan(_Strict):
    """What a chat agent remembers about each person it talks to, and for how long.
    `remember` names kinds of facts (never the facts); `retention_days` None keeps them
    until the person deletes them."""

    remember: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=120)]],
        Field(min_length=1, max_length=MAX_MEMORY_KINDS),
    ]
    retention_days: Annotated[int, Field(ge=1, le=3650)] | None = None

    @field_validator("remember")
    @classmethod
    def _unique_kinds(cls, kinds: list[str]) -> list[str]:
        kinds = [k.strip() for k in kinds]
        if any(not k for k in kinds):
            raise ValueError("a kind of memory can't be blank")
        if len({k.casefold() for k in kinds}) != len(kinds):
            raise ValueError("each kind of memory can be listed only once")
        return kinds


def memory_words(plan: MemoryPlan) -> list[str]:
    days = plan.retention_days
    kept = (
        "Kept until deleted" if days is None else f"Kept for {days} day{'' if days == 1 else 's'}"
    )
    return [*plan.remember, kept]


class Example(_Strict):
    input: Text
    checks: Annotated[list[Text], Field(min_length=1, max_length=4)]


class Complexity(_Strict):
    multi_step: bool = False
    long_or_nuanced_writing: bool = False
    strict_structured_output: bool = False
    long_input: bool = False
    high_stakes: bool = False
    user_facing: bool = False


class TeamMember(_Strict):
    """One member of a lead's team: an existing agent of the owner's (`agent_id`, reused as
    it is) or a new member planned with submit_member_plan (`draft_key`). Exactly one."""

    role: Annotated[str, Field(min_length=1, max_length=120)]
    why: Annotated[str, Field(min_length=1, max_length=240)]
    agent_id: Annotated[str, Field(min_length=1)] | None = None
    draft_key: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")] | None = None

    @model_validator(mode="after")
    def _one_ref(self) -> "TeamMember":
        if (self.agent_id is None) == (self.draft_key is None):
            raise ValueError("A team member needs exactly one of agentId or draftKey.")
        return self


class TeamPlan(_Strict):
    """A lead AI employee's team: its members and, in plain words, who asks whom for what
    and what the lead checks."""

    members: Annotated[list[TeamMember], Field(min_length=1)]
    how: Annotated[str, Field(min_length=1, max_length=1000)]

    @model_validator(mode="after")
    def _limits(self) -> "TeamPlan":
        if len(self.members) > MAX_TEAM_MEMBERS:
            raise ValueError(TOO_MANY_MEMBERS)
        ids = [m.agent_id for m in self.members if m.agent_id is not None]
        keys = [m.draft_key for m in self.members if m.draft_key is not None]
        if len(set(ids)) != len(ids):
            raise ValueError("Each existing agent can be in the team once.")
        if len(set(keys)) != len(keys):
            raise ValueError("Each new member's draftKey can be in the team once.")
        if len(keys) > MAX_NEW_MEMBERS:
            raise ValueError(TOO_MANY_NEW)
        return self


MAX_SKILLS = 20


class SkillRef(_Strict):
    """A skill the agent can load when it needs it: a name from the owner's library (or
    Zerolag's) and the version pinned. The builder leaves the version out; storing the plan
    fills it with the latest. `owner_id` (stored `ownerId`) names a colleague whose skill it
    is, shared with the agent's owner; without it the pin means the owner's own or Zerolag's."""

    name: Annotated[str, Field(min_length=1, max_length=64)]
    version: Annotated[int, Field(ge=1)] | None = None
    owner_id: Annotated[
        str | None,
        Field(
            max_length=64,
            description="Only for a skill a colleague shares: its ownerId from list_skills.",
        ),
    ] = None

    @model_serializer(mode="wrap")
    def _without_owner(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A pin of the owner's own skill (or Zerolag's) is stored as before: no owner."""
        out = handler(self)
        if self.owner_id is None:
            out.pop("ownerId", None)
            out.pop("owner_id", None)
        return out


class Prd(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    job: Annotated[str, Field(min_length=1, max_length=240)]
    template: Literal["chat", "io", "task", "employee"]
    input: Text
    output: Text
    rules: Annotated[list[Text], Field(min_length=1, max_length=10)]
    out_of_scope: Annotated[list[Text], Field(max_length=8)]
    tone: Text
    examples: Annotated[list[Example], Field(min_length=3, max_length=5)]
    complexity: Complexity
    # Optional so plans stored before these existed still validate.
    output_format: Literal["text", "json"] = "text"
    output_schema: dict[str, Any] | None = None
    tools: list[ToolName] = Field(default_factory=list)
    task: TaskPlan | None = None
    knowledge: KnowledgePlan | None = None
    # What a chat agent remembers about each person it talks to.
    memory: MemoryPlan | None = None
    # An AI employee's role, apps, routines, knowledge bases and approvals (template
    # "employee"). Approving such a plan activates the employee; nothing is built.
    employee: EmployeePlan | None = None
    # An AI employee that leads a team (Level 9): the members it may ask.
    team: TeamPlan | None = None
    # Skills from the account's library the agent loads when a task fits (optional, so plans
    # stored before skills existed still validate).
    skills: Annotated[list[SkillRef], Field(max_length=MAX_SKILLS)] = Field(default_factory=list)

    @field_validator("skills")
    @classmethod
    def _unique_skills(cls, skills: list[SkillRef]) -> list[SkillRef]:
        if len({r.name for r in skills}) != len(skills):
            raise ValueError("each skill can be attached only once")
        return skills

    @model_validator(mode="after")
    def _team_lead(self) -> "Prd":
        if self.team is not None and self.template != "employee":
            raise ValueError(TEAM_NEEDS_EMPLOYEE)
        return self

    @model_validator(mode="after")
    def _employee_settings(self) -> "Prd":
        if self.template == "employee":
            if self.employee is None:
                raise ValueError("An AI employee needs its employee settings.")
            if self.task is not None or self.knowledge is not None:
                raise ValueError(
                    "An AI employee has no task or knowledge section: its knowledge bases "
                    "go in employee.knowledgeBases."
                )
            # Its tools come from the employee runtime and its apps from employee.apps.
            self.tools = []
        elif self.employee is not None:
            raise ValueError("Only an AI employee has employee settings.")
        return self

    @model_validator(mode="after")
    def _memory_is_for_chat(self) -> "Prd":
        if self.memory is not None and self.template != "chat":
            raise ValueError("Memory is for chat agents.")
        return self

    @model_validator(mode="after")
    def _knowledge_tool(self) -> "Prd":
        """A knowledge agent searches its documents with knowledge_search: added when missing."""
        if self.knowledge is not None and "knowledge_search" not in self.tools:
            self.tools = [*self.tools, "knowledge_search"]
        return self

    @model_validator(mode="after")
    def _task_settings(self) -> "Prd":
        if self.template == "task" and self.task is None:
            raise ValueError("A long-running agent needs its task settings.")
        if self.template != "task" and self.task is not None:
            raise ValueError("Only a long-running agent has task settings.")
        if self.task is not None and self.task.shape == "research" and not self.tools:
            raise ValueError("A research task needs at least one tool.")
        return self

    @field_validator("tools")
    @classmethod
    def _unique_tools(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools):
            raise ValueError("each tool can be listed only once")
        return tools

    @field_validator("output_schema")
    @classmethod
    def _bounded_schema(cls, schema: dict[str, Any] | None) -> dict[str, Any] | None:
        if schema is not None:
            vet_schema(schema)
        return schema


class ModelTier(_Strict):
    tier: Literal["small", "standard"]
    reason: str
    model_id: str


class PrdView(Prd):
    """A stored PRD as the server returns it: server-set tier, version and the fields
    changed since the previous version. `prd_versions.data` holds this, by alias."""

    model_tier: ModelTier
    version: int
    changed: list[str] = Field(default_factory=list)


_SMALL_REASON = "Fast and low-cost — a short, single-purpose job."
_FACTS = (
    ("high_stakes", "it gives advice where mistakes matter"),
    ("multi_step", "it works through several steps"),
    ("long_or_nuanced_writing", "it writes long or nuanced text"),
    ("strict_structured_output", "it must return exact structured output"),
    ("long_input", "it reads very long input"),
)


def tier_for(
    prd: Prd,
    catalog: Catalog,
    keys: Mapping[str, str],
    override: Literal["small", "standard"] | None = None,
) -> ModelTier:
    tier = override or _picked(prd)
    assert tier != "large"
    model = catalog.resolve_tier(
        tier, prefer_provider="anthropic", configured_providers=configured_providers(catalog, keys)
    )
    if tier == "small":
        reason = _SMALL_REASON
    else:
        fact = next((p for f, p in _FACTS if getattr(prd.complexity, f)), None)
        reason = f"Smarter, costs more — {fact}." if fact else "Smarter, costs more."
    return ModelTier(tier=tier, reason=reason, model_id=model.id)


def _picked(prd: Prd) -> str:
    return pick_tier(RouterComplexity(**prd.complexity.model_dump(by_alias=False)))


_DIFF_FIELDS = (
    "name", "job", "template", "input", "output", "rules", "out_of_scope", "tone", "examples",
    "tools", "task", "knowledge", "memory", "employee", "team", "skills",
)  # fmt: skip


def diff_fields(old: Prd, new: Prd) -> list[str]:
    """camelCase names of the UI PrdField values that differ, plus modelTier when the
    complexity change moves the picked tier (a fact that leaves the tier alone is not shown)."""
    changed = [to_camel(f) for f in _DIFF_FIELDS if getattr(old, f) != getattr(new, f)]
    if _picked(old) != _picked(new):
        changed.append("modelTier")
    return changed
