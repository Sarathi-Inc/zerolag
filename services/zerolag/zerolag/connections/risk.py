"""Risk levels for app actions: read | write | send | delete | pay.

Precedence: YAML overrides, the provider's hint, name patterns, then `write`.
When a name matches several levels, the stronger one wins.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml

from zerolag.config import REPO_ROOT
from zerolag.connections.provider import ActionInfo
from zerolag.connections.sql_risk import read_only_sql

Risk = Literal["read", "write", "send", "delete", "pay"]

RISK_CONFIG = REPO_ROOT / "config" / "app_risk.yaml"

# Strongest first.
_RANK: tuple[Risk, ...] = ("pay", "delete", "send", "write", "read")
_LEVELS = set(_RANK)

_WORDS: dict[Risk, str] = {
    "read": "FETCH|GET|LIST|SEARCH|READ|FIND|RETRIEVE|DOWNLOAD",
    "send": "SEND|POST_MESSAGE|REPLY|FORWARD|INVITE",
    "delete": "DELETE|TRASH|REMOVE|ARCHIVE|DESTROY",
    "pay": "PAY|CHARGE|PAYMENT|REFUND|TRANSFER",
    "write": "CREATE|UPDATE|UPLOAD|MOVE|ADD|SET|PATCH|PUT|INSERT|MODIFY",
}
_PATTERNS: dict[Risk, re.Pattern[str]] = {
    level: re.compile(rf"(?<![A-Z0-9])(?:{words})(?![A-Z0-9])") for level, words in _WORDS.items()
}


@lru_cache(maxsize=4)
def _load_overrides(path: Path) -> dict[str, Risk]:
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}
    raw = data.get("overrides") or {}
    return {str(k): v for k, v in raw.items() if v in _LEVELS}


@lru_cache(maxsize=4)
def _load_sql_actions(path: Path) -> dict[str, str]:
    """Each SQL action's name and the argument that holds its query."""
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}
    raw = data.get("sql_actions") or {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}


def _one_hint(h: str) -> Risk | None:
    h = h.strip().lower()
    if h in _LEVELS:
        return h  # type: ignore[return-value]
    if h in ("readonlyhint", "readonly", "read_only"):
        return "read"
    if h in ("destructivehint", "destructive"):
        return "delete"
    return None


def _from_hint(hint: str | None) -> Risk | None:
    """Hints arrive as comma-joined tags; the strongest recognised one wins."""
    if not hint:
        return None
    found = [r for r in (_one_hint(h) for h in hint.split(",")) if r]
    return min(found, key=_RANK.index) if found else None


def _from_name(name: str) -> Risk | None:
    upper = name.upper()
    for level in _RANK:
        if _PATTERNS[level].search(upper):
            return level
    return None


def classify(app: str, action: ActionInfo, overrides_path: Path | None = None) -> Risk:
    overrides = _load_overrides(overrides_path or RISK_CONFIG)
    if action.name in overrides:
        return overrides[action.name]
    hint, named = _from_hint(action.risk_hint), _from_name(action.name)
    found = [r for r in (hint, named) if r]
    # The stronger of hint and name wins, so a name that implies delete/send/pay
    # vetoes a "read" hint.
    return min(found, key=_RANK.index) if found else "write"


def call_risk(
    app: str, action: str, risk: Risk, args: dict[str, Any], overrides_path: Path | None = None
) -> Risk:
    """The risk of one call: a listed SQL action whose query is clearly read-only is a read;
    every other call keeps the action's own risk."""
    arg = _load_sql_actions(overrides_path or RISK_CONFIG).get(action)
    if arg is not None and isinstance(args, dict) and read_only_sql(args.get(arg)):
        return "read"
    return risk
