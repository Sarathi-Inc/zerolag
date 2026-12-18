"""What a plan adds that could act in the world: the risky part of a token's plan approval.

`risky_additions` compares two stored plans (the last approved one, None for a new agent, and
the latest) and names, in plain phrases, each app action added whose risk (by its name, as
`connections.risk` reads it) isn't a read, each app widened to all its actions, and the browser
when a browser tool is added."""

from typing import Any

from zerolag.assistant.steps import app_name
from zerolag.builder.prd import BROWSER_TOOLS
from zerolag.connections.risk import _from_name

BROWSER = "the browser"
_VERBS = {"write": "writes", "send": "sends", "delete": "deletes", "pay": "pays"}


def _grants(data: dict[str, Any] | None) -> dict[str, list[str] | None]:
    """A stored plan's employee apps: app → its actions (None: every action)."""
    employee = (data or {}).get("employee")
    apps = employee.get("apps") if isinstance(employee, dict) else None
    out: dict[str, list[str] | None] = {}
    for grant in apps or []:
        if not isinstance(grant, dict) or not isinstance(grant.get("app"), str):
            continue
        actions = grant.get("actions")
        names = [a for a in actions if isinstance(a, str)] if isinstance(actions, list) else None
        out[grant["app"].strip().lower()] = names
    return out


def _tools(data: dict[str, Any] | None) -> set[str]:
    tools = (data or {}).get("tools")
    return {t for t in tools if isinstance(t, str)} if isinstance(tools, list) else set()


def risky_additions(previous: dict[str, Any] | None, latest: dict[str, Any]) -> list[str]:
    """Plain phrases for what `latest` adds over `previous` that isn't a read: "sends with
    Gmail", "all Slack actions", "the browser". Empty when it adds nothing risky."""
    phrases: list[str] = []

    def add(phrase: str) -> None:
        if phrase not in phrases:
            phrases.append(phrase)

    before = _grants(previous)
    for app, actions in _grants(latest).items():
        had = before.get(app, [])
        if had is None:  # it had every action already
            continue
        if actions is None:
            add(f"all {app_name(app)} actions")
            continue
        for action in actions:
            if action in had:
                continue
            risk = _from_name(action) or "write"  # an unknown name counts as a write
            if risk != "read":
                add(f"{_VERBS[risk]} with {app_name(app)}")
    had_tools = _tools(previous)
    if any(t in BROWSER_TOOLS and t not in had_tools for t in _tools(latest)):
        add(BROWSER)
    return phrases
