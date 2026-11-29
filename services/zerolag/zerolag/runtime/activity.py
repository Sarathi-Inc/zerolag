"""Activity: an agent's real runs, read from its own run history.

Zerolag keeps no copy of an agent's runs: each agent records them in its own SQLite file
(`/agent/data/runs.db`) and serves them at `GET /v1/runs`. This module calls that endpoint
server-side with the agent's key, so the key never reaches the browser:

- the deployed container when it runs (its key is read back from the container's
  environment and checked against the stored hash; its history is on the `zl-data-<slug>`
  volume, so it survives redeploys);
- else the live test session (its key is in memory; its history ends with the session);
- else an empty state.

What the agent sends is not trusted: the page is capped, each run is checked field by
field, long fields are cut (4 KB in the list, 64 KB for one run), and a reply that can't be
read is an `error` in a 200, never a 500.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from sqlalchemy import select

from zerolag.builder.models import Project
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import agents, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable, container_name
from zerolag.scoped import OwnerScope, owner_scope

log = logging.getLogger(__name__)

PAGE_MAX = 100
PAGE_DEFAULT = 20
LIST_FIELD_MAX = 4 * 1024  # bytes (UTF-8) per text field in the list
DETAIL_FIELD_MAX = 64 * 1024  # bytes per text field for one run
ID_MAX = 200
CURSOR_PATTERN = r"^[0-9]{1,18}$"  # the templates' cursor: the last run's sequence number
# A run's tool calls: at most this many are passed on, each input cut like the template's
# own list (512) and detail (2 KB); short fields have their own caps.
TOOL_CALLS_MAX = 20
LIST_TOOL_INPUT_MAX = 512
DETAIL_TOOL_INPUT_MAX = 2 * 1024
TOOL_ERROR_MAX = 1024

UNREADABLE_MESSAGE = "The agent's run history couldn't be read."
NO_SOURCE_MESSAGE = "Deploy or start a test session to see runs."
NO_RUN_MESSAGE = "No run with that id."

# camelCase name -> (the agent's field, max characters) for short string fields.
_SHORT = {
    "createdAt": ("created_at", 64),
    "status": ("status", 16),
    "model": ("model", 200),
    "conversationId": ("conversation_id", ID_MAX),
}
_COUNTS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "latencyMs": "latency_ms",
}
_TEXT = ("input", "output", "error")
_INT_MAX = 2**53 - 1  # what a browser's number holds exactly


@dataclass
class _Source:
    kind: str  # "deployed" | "test"
    container: str
    key: str
    secrets: list[str] = field(default_factory=list)  # never passed on if the agent echoes


class _Unreadable(Exception):
    pass


# --- where the runs come from ---------------------------------------------------------------


async def _deployed(app: FastAPI, project_id: str) -> _Source | None:
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))
        await s.commit()  # no connection held while the container is asked
    if (
        runtime is None
        or not runtime.slug
        or runtime.deployed_status in ("none", "stopped")
        or not runtime.agent_key_hash
    ):
        return None
    name = runtime.deployed_container or container_name("deployed", runtime.slug)
    target = app.state.target
    try:
        if await target.status(name) != "running":
            return None
        env = await target.env(name) or {}
    except RuntimeUnavailable:
        return None
    key = env.get("AGENT_API_KEY", "")
    if not key or hash_token(key) != runtime.agent_key_hash:
        log.warning("deployed agent of %s doesn't hold its key; runs not read", project_id)
        return None
    return _Source("deployed", name, key, [key, env.get("MODEL_API_KEY", "")])


async def _test_session(app: FastAPI, project_id: str) -> _Source | None:
    session = preview._live(app, project_id, datetime.now(UTC))
    key = app.state.preview_keys.get(project_id)
    if session is None or not key:
        return None
    try:
        if await app.state.target.status(session.container) != "running":
            return None
    except RuntimeUnavailable:
        return None
    return _Source("test", session.container, key, [key, session.model_token])


async def _source(app: FastAPI, project_id: str) -> _Source | None:
    return await _deployed(app, project_id) or await _test_session(app, project_id)


# --- reading and checking what the agent sends ----------------------------------------------


async def _read(
    app: FastAPI, src: _Source, path: str, params: dict[str, str] | None = None
) -> tuple[int, Any]:
    """(status, parsed JSON) from the agent. Raises `_Unreadable` for anything else."""
    try:
        status, body = await agents.get_agent(app, src.container, src.key, path, params)
    except (httpx.HTTPError, agents.ReplyTooLarge, RuntimeUnavailable) as e:
        log.warning("couldn't read %s from %s: %r", path, src.container, e)
        raise _Unreadable from None
    if status != 200:
        return status, None
    if any(secret and secret.encode() in body for secret in src.secrets):
        log.warning("agent %s echoed its key in its run history; withheld", src.container)
        raise _Unreadable
    try:
        return status, json.loads(body)
    except (ValueError, RecursionError):
        raise _Unreadable from None


def _cut(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text, False
    return raw[:max_bytes].decode("utf-8", "ignore"), True  # on a character boundary


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)  # a structured input
    except (TypeError, ValueError, RecursionError):
        return None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _INT_MAX:
        return None
    return value


def _cost(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value < 1_000_000 else None  # also drops NaN and infinity


def clean_run(raw: Any, max_bytes: int, detail: bool = False) -> dict[str, Any] | None:
    """One run in Zerolag's shape, or None when it has no usable id. Wrong types become
    null; text fields are cut to `max_bytes` (and `truncated` says so). `detail` picks the
    longer tool-input cut used on a single run's page."""
    if not isinstance(raw, dict):
        return None
    run_id = raw.get("id")
    if not isinstance(run_id, str) or not 0 < len(run_id) <= ID_MAX:
        return None
    out: dict[str, Any] = {"id": run_id}
    for name, (key, limit) in _SHORT.items():
        value = raw.get(key)
        out[name] = value if isinstance(value, str) and len(value) <= limit else None
    truncated = False
    for name in _TEXT:
        value = raw.get(name)
        text = _text(value) if name == "input" else (value if isinstance(value, str) else None)
        if text is not None:
            text, cut = _cut(text, max_bytes)
            truncated = truncated or cut
        out[name] = text
    for name, key in _COUNTS.items():
        out[name] = _count(raw.get(key))
    out["toolCalls"], cut = _tool_calls(
        raw.get("tool_calls"), DETAIL_TOOL_INPUT_MAX if detail else LIST_TOOL_INPUT_MAX
    )
    out["truncated"] = truncated or cut
    return {k: out[k] for k in _ORDER}


def _tool_calls(raw: Any, input_max: int) -> tuple[list[dict[str, Any]], bool]:
    """The run's tool calls in Zerolag's shape (wrong types become null), and whether
    anything was cut."""
    if not isinstance(raw, list):
        return [], False
    calls: list[dict[str, Any]] = []
    truncated = len([c for c in raw if isinstance(c, dict)]) > TOOL_CALLS_MAX
    for c in raw:
        if len(calls) == TOOL_CALLS_MAX:
            break
        if not isinstance(c, dict):
            continue
        name, provider, error, ok = c.get("name"), c.get("provider"), c.get("error"), c.get("ok")
        text = _text(c.get("input"))
        if text is not None:
            text, cut = _cut(text, input_max)
            truncated = truncated or cut
        if isinstance(error, str):
            error, cut = _cut(error, TOOL_ERROR_MAX)
            truncated = truncated or cut
        calls.append(
            {
                "name": name if isinstance(name, str) and len(name) <= 64 else None,
                "input": text,
                "ok": ok if isinstance(ok, bool) else None,
                "error": error if isinstance(error, str) else None,
                "provider": provider if isinstance(provider, str) and len(provider) <= 32 else None,
                "latencyMs": _count(c.get("latency_ms")),
                "costUsd": _cost(c.get("cost_usd")),
            }
        )
    return calls, truncated


_ORDER = (
    "id",
    "createdAt",
    "status",
    "input",
    "output",
    "model",
    "inputTokens",
    "outputTokens",
    "latencyMs",
    "error",
    "conversationId",
    "toolCalls",
    "truncated",
)


def _cursor(value: Any) -> str | None:
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
        return value
    return None


def _leaks(src: _Source, content: Any) -> bool:
    text = json.dumps(content)
    return any(secret and secret in text for secret in src.secrets)


def _page(source: str | None, runs: list, cursor: str | None, error: str | None = None) -> dict:
    return {"source": source, "runs": runs, "nextCursor": cursor, "error": error}


# --- routes ---------------------------------------------------------------------------------

router = APIRouter(prefix="/api/projects", tags=["activity"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]
RunId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


async def _owned(project_id: str, scope: Scope) -> Project:
    project = await scope.get(Project, project_id)
    await scope.db.commit()  # hold no connection while the agent answers
    return project


Owned = Annotated[Project, Depends(_owned)]


@router.get("/{project_id}/runs")
async def list_runs(
    request: Request,
    project: Owned,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
    cursor: Annotated[str | None, Query(pattern=CURSOR_PATTERN)] = None,
) -> dict[str, Any]:
    src = await _source(request.app, project.id)
    if src is None:
        return _page(None, [], None)
    params = {"limit": str(limit), **({"cursor": cursor} if cursor else {})}
    try:
        status, data = await _read(request.app, src, "/v1/runs", params)
    except _Unreadable:
        return _page(src.kind, [], None, UNREADABLE_MESSAGE)
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        log.warning("agent %s sent an unreadable run list (%s)", src.container, status)
        return _page(src.kind, [], None, UNREADABLE_MESSAGE)
    runs = [
        r for raw in data["runs"][:limit] if (r := clean_run(raw, LIST_FIELD_MAX, detail=False))
    ]
    page = _page(src.kind, runs, _cursor(data.get("next_cursor")))
    if _leaks(src, page):
        return _page(src.kind, [], None, UNREADABLE_MESSAGE)
    return page


@router.get("/{project_id}/runs/{run_id}")
async def get_run(run_id: RunId, request: Request, project: Owned) -> dict[str, Any]:
    src = await _source(request.app, project.id)
    if src is None:
        raise HTTPException(status_code=409, detail=NO_SOURCE_MESSAGE)
    try:
        status, data = await _read(request.app, src, f"/v1/runs/{run_id}")
    except _Unreadable:
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
    if status == 404:
        raise HTTPException(status_code=404, detail=NO_RUN_MESSAGE)
    run = clean_run(data, DETAIL_FIELD_MAX, detail=True) if status == 200 else None
    if run is None or run["id"] != run_id or _leaks(src, run):
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE)
    return run
