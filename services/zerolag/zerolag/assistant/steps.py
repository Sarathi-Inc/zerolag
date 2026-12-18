"""A job's tool steps in words, for the person watching a Delegate task.

Each summary is built from the step's own input only, never from its result: a result is
untrusted data (a page or an email could say anything), and a summary is shown as fact.
"""

import re
from typing import Any
from urllib.parse import urlsplit

from zerolag.connections import tools as app_tools
from zerolag.memory import tools as memory
from zerolag.skills import tools as skills

GOAL_MAX = 80
QUERY_MAX = 80
REMEMBERS = "Checked what it remembers"


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return f"{text[: limit - 3]}..." if len(text) > limit else text


def _text(data: dict, key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def app_name(slug: str) -> str:
    """ "Gmail" from "gmail", "Google Calendar" from "google_calendar" (as Approvals shows it)."""
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[_\-\s]+", slug) if w)


def action_name(action: str, app: str = "") -> str:
    """ "Send email" from "send_email" (as Approvals shows it); an app's own prefix
    ("GMAIL_SEND_EMAIL" in gmail) is dropped."""
    if app and action.lower().startswith(app.lower() + "_"):
        action = action[len(app) + 1 :]
    words = re.sub(r"[_\-.]+", " ", action).strip().lower()
    return words[:1].upper() + words[1:]


def words(name: str) -> str:
    """A tool's name in words: "datetime_now" → "Datetime now"."""
    return action_name(name) or "A tool"


def _app_step(name: str, data: dict) -> str:
    if name == app_tools.APP_PROPOSE:
        actions = [a for a in data.get("actions") or [] if isinstance(a, dict)]
        if not actions:
            return words(name)
        first = actions[0]
        app = _text(first, "app")
        more = f" and {len(actions) - 1} more" if len(actions) > 1 else ""
        return f"{app_name(app)}: {action_name(_text(first, 'action'), app)}{more}"
    app = _text(data, "app")
    action = _text(data, "action")
    if not app or not action:
        return f"{app_name(app)}: {words(name)}" if app else words(name)
    return f"{app_name(app)}: {action_name(action, app)}"


def _skill_step(name: str, data: dict, result: Any) -> str:
    skill = _text(data, "name") or "a skill"
    # The version comes from Zerolag's own tool result (a number), never from skill text.
    version = result.get("version") if isinstance(result, dict) else None
    suffix = f" (v{version})" if isinstance(version, int) and not isinstance(version, bool) else ""
    return f"Used skill {skill}{suffix}"


def summary(name: str, data: Any, result: Any = None) -> str:
    data = data if isinstance(data, dict) else {}
    if name in skills.NAMES:
        return _skill_step(name, data, result)
    if name == "web_search":
        return f"Searched the web for “{_cut(_text(data, 'query'), QUERY_MAX)}”"
    if name == "read_page":
        host = urlsplit(_text(data, "url")).hostname
        return f"Read {host}" if host else "Read a page"
    if name == "browser_task":
        return f"Used the browser: {_cut(_text(data, 'goal'), GOAL_MAX)}"
    if name in (app_tools.APP_RUN, app_tools.APP_PROPOSE):
        return _app_step(name, data)
    if name == "knowledge_search":
        return f"Searched your knowledge for “{_cut(_text(data, 'query'), QUERY_MAX)}”"
    if name in memory.NAMES:
        return REMEMBERS
    return words(name)
