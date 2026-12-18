from collections.abc import Mapping

from fastapi import APIRouter, Request
from pydantic import BaseModel

from zerolag.models_catalog.catalog import Catalog
from zerolag.models_catalog.routing import effective_route

CAN_BUILD = (
    "Chat agents and one-shot input → output agents, each driven by one prompt and a set of "
    "rules; and long research and batch tasks, up to 4 hours, with progress, stop and webhooks."
)
KNOWLEDGE = (
    "Agents that answer from your documents and your company's knowledge, with page citations."
)
EMPLOYEES = (
    "AI employees that work on their own in your connected apps (Gmail, Slack, Drive…) and "
    "in a web browser, on a schedule or when new email arrives, and ask for your approval "
    "before they send, change or pay for anything."
)
TOOLS = "Agents that search the web, read pages, fetch public data, calculate and know the date"
CHECKED = "Every agent is tested against example cases from its plan before it's marked ready."
USE = (
    "Deployed agents get a REST API, an MCP server and an A2A agent card, behind an API key. "
    "AI employees can take tasks from your own software over a REST API, MCP or A2A, with their own keys, "
    "and your own AI tools reach them, and Delegate, through Zerolag's MCP server with a personal token."
)
HISTORY = "Every run is recorded with its cost."
MEMORY = (
    "Memory: chat agents remember each of their users across conversations (you choose what "
    "and for how long, and can delete a user's data); AI employees and Delegate remember you."
)
LEARNING = (
    "Learn from feedback (chat agents, io agents and AI employees): propose improved "
    "instructions from ratings and test them against saved cases"
)
SELF_EVOLVING = (
    "Self-evolving: agents notice when they get worse, improve themselves within a daily "
    "budget, and release a change only when it meets the release standard (saved tests, "
    "quality, cost); they ask you before each release until they earn Automatic, watch "
    "themselves after it and roll back by themselves if live results get worse"
)
TEAMS = (
    "Teams: a lead AI employee that hands parts of its work to your other agents and AI "
    "employees, reusing the ones you have and building the missing ones."
)
SKILLS = "Skills: Zerolag's, imported or your own, attached by the builder."

# Must match docs/agent-builder-capability-levels.md (the source of truth for levels).
NOT_YET = [
    ("Organisations, departments and sharing", "Level 10"),
    ("Teams with agents outside Zerolag", "a later release"),
    ("Finding new skills on its own", "a later release"),
    ("Voice agents", "a later release"),
]


class NotYet(BaseModel):
    feature: str
    level: str


class Capabilities(BaseModel):
    can_build: str
    tools: str
    knowledge: str
    employees: str
    checked: str
    use: str
    history: str
    memory: str
    learning: str
    self_evolving: str
    teams: str
    skills: str
    models: list[str]
    not_yet: list[NotYet]


def capabilities(catalog: Catalog, keys: Mapping[str, str]) -> Capabilities:
    return Capabilities(
        can_build=CAN_BUILD,
        tools=TOOLS,
        knowledge=KNOWLEDGE,
        employees=EMPLOYEES,
        checked=CHECKED,
        use=USE,
        history=HISTORY,
        memory=MEMORY,
        learning=LEARNING,
        self_evolving=SELF_EVOLVING,
        teams=TEAMS,
        skills=SKILLS,
        models=[m.label for m in catalog.models if m.enabled and effective_route(catalog, m, keys)],
        not_yet=[NotYet(feature=f, level=lv) for f, lv in NOT_YET],
    )


def capability_text(c: Capabilities) -> str:
    lines = [
        "I can build:",
        f"- {c.can_build}",
        f"- {c.tools}",
        f"- {c.knowledge}",
        f"- {c.employees}",
        f"- {c.checked}",
        f"- {c.use}",
        f"- {c.history}",
        f"- {c.memory}",
        f"- {c.learning}",
        f"- {c.self_evolving}",
        f"- {c.teams}",
        f"- {c.skills}",
        f"- Models available: {', '.join(c.models)}",
        "",
        "Not yet:",
        *(f"- {n.feature} ({n.level})" for n in c.not_yet),
    ]
    return "\n".join(lines)


router = APIRouter(prefix="/api/capabilities")


@router.get("")
async def get_capabilities(request: Request) -> Capabilities:
    return capabilities(request.app.state.catalog, request.app.state.provider_keys)
