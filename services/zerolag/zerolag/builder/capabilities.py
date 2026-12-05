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
    "AI employees that work on their own in your connected apps (Gmail, Slack, Drive…), on a "
    "schedule or when new email arrives, and ask for your approval before they send, change "
    "or pay for anything."
)
TOOLS = "Agents that search the web, read pages, fetch public data, calculate and know the date"
CHECKED = "Every agent is tested against example cases from its plan before it's marked ready."
USE = "Deployed agents get a REST API, an MCP server and an A2A agent card, behind an API key."
HISTORY = "Every run is recorded with its cost."

NOT_YET = [
    ("Memory across conversations", "Level 6"),
    ("Learning from feedback", "Level 7"),
    ("Teams of agents", "Level 8"),
    ("Finding new skills on its own", "Level 9"),
    ("Browser tasks", "a later release"),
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
