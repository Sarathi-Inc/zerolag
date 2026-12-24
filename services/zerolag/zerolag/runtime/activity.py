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

A long-running (`task`) agent's tasks are read the same way from `GET /v1/tasks`: a page of
tasks, and one task with its first 100 items (`/items`) and up to 500 events, read from its
event stream (`/events`) until it ends, goes quiet (a keep-alive, or `EVENTS_IDLE_S` without
a chunk: the rest hasn't happened yet) or `EVENTS_TOTAL_S` pass.
"""

import asyncio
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
from zerolag.proxy.limits import json_for_collaborator
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import agents, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable, container_name
from zerolag.sharing.access import Agent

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
NO_TASK_SOURCE_MESSAGE = "Deploy or start a test session to see tasks."
NO_TASK_MESSAGE = "No task with that id."

# Tasks: the statuses an agent's task can have, and the caps on one task's detail.
TASK_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled", "stopped", "interrupted")
TASK_STATUS_PATTERN = "^(" + "|".join(TASK_STATUSES) + ")$"
TASK_SHAPES = ("research", "batch")
EVENTS_MAX = 500
ITEMS_MAX = 100
EVENT_DATA_MAX = 4 * 1024  # bytes of one event's JSON data; past it the data is dropped
ITEM_FIELD_MAX = 4 * 1024  # bytes per text field of one item
EVENT_TYPE_MAX = 16
EVENTS_MAX_BYTES = 8 * 1024 * 1024  # an event stream longer than this is not read on
EVENTS_IDLE_S = 1.0  # no chunk for this long: the stream has caught up with the task
EVENTS_TOTAL_S = 10.0  # the longest an event stream is read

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


async def deployed_source(app: FastAPI, project_id: str) -> _Source | None:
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
    secrets = [key, env.get("MODEL_API_KEY", ""), env.get("WEBHOOK_SECRET", "")]
    return _Source("deployed", name, key, secrets)


async def _test_session(app: FastAPI, project_id: str, person_id: str) -> _Source | None:
    """The person's own test session of the project (never anyone else's)."""
    session = preview.live_session(app, (project_id, person_id), datetime.now(UTC))
    key = app.state.preview_keys.get((project_id, person_id))
    if session is None or not key:
        return None
    try:
        if await app.state.target.status(session.container) != "running":
            return None
    except RuntimeUnavailable:
        return None
    return _Source("test", session.container, key, [key, session.model_token])


async def _source(app: FastAPI, project: Project) -> _Source | None:
    """The deployed agent, else the owner's own test session (Activity is the owner's)."""
    return await deployed_source(app, project.id) or await _test_session(
        app, project.id, project.owner_id
    )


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

RunId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


async def _owned(request: Request, access: Agent) -> Project:
    """The owner or a collaborator (who acts as the owner); anyone else gets a 404, a
    co-editor too (the owner's real runs and conversations stay the owner's). A
    collaborator's view hides the owner's spending refusals (`_seen`)."""
    if access.role == "editor":
        raise HTTPException(status_code=404, detail="Not found")
    request.state.collaborator = access.role == "collaborator"
    await access.scope.db.commit()  # hold no connection while the agent answers
    return access.project


Owned = Annotated[Project, Depends(_owned)]


def _seen(request: Request, out: dict[str, Any]) -> dict[str, Any]:
    """Runs and tasks as the person sees them: a collaborator gets the owner's spending
    refusals (a deployed agent's "share of today's limit") as `OWNER_LIMIT_MESSAGE`."""
    if getattr(request.state, "collaborator", False):
        return json_for_collaborator(out)
    return out


@router.get("/{project_id}/runs")
async def list_runs(
    request: Request,
    project: Owned,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
    cursor: Annotated[str | None, Query(pattern=CURSOR_PATTERN)] = None,
) -> dict[str, Any]:
    src = await _source(request.app, project)
    if src is None:
        return _page(None, [], None)
    params = {"limit": str(limit), "allUsers": "true", **({"cursor": cursor} if cursor else {})}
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
    return _seen(request, page)


@router.get("/{project_id}/runs/{run_id}")
async def get_run(run_id: RunId, request: Request, project: Owned) -> dict[str, Any]:
    src = await _source(request.app, project)
    if src is None:
        raise HTTPException(status_code=409, detail=NO_SOURCE_MESSAGE)
    try:
        status, data = await _read(request.app, src, f"/v1/runs/{run_id}", {"allUsers": "true"})
    except _Unreadable:
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
    if status == 404:
        raise HTTPException(status_code=404, detail=NO_RUN_MESSAGE)
    run = clean_run(data, DETAIL_FIELD_MAX, detail=True) if status == 200 else None
    if run is None or run["id"] != run_id or _leaks(src, run):
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE)
    return _seen(request, run)


# --- one run with its conversation, for feedback ----------------------------------------------

HISTORY_TURNS = 20  # the most earlier turns kept before a rated run
HISTORY_PAGES = 5  # pages of 100 runs read to find them


class NoSource(Exception):
    """Neither the wanted deployed agent nor a test session is running."""


async def read_run(
    app: FastAPI, project_id: str, run_id: str, origin: str, person_id: str
) -> tuple[dict[str, Any], list[dict[str, str]]] | None:
    """One run (any user) and the conversation before it, or None when the agent has no such
    run. `origin` "test" reads the test session; "activity" the deployed agent, else the test
    session. The test session is `person_id`'s own (whoever rates the run). Raises `NoSource`
    and `_Unreadable`.

    The history is the same conversation's earlier succeeded runs, oldest first, at most
    `HISTORY_TURNS` of them as user and assistant messages. The agent's run list has no
    conversation filter, so up to `HISTORY_PAGES` pages of 100 newest-first runs are read and
    filtered by conversation id and time; nothing about the run is trusted beyond `clean_run`."""
    if origin == "test":
        src = await _test_session(app, project_id, person_id)
    else:
        src = await deployed_source(app, project_id) or await _test_session(
            app, project_id, person_id
        )
    if src is None:
        raise NoSource
    status, data = await _read(app, src, f"/v1/runs/{run_id}", {"allUsers": "true"})
    if status == 404:
        return None
    run = clean_run(data, DETAIL_FIELD_MAX, detail=True) if status == 200 else None
    if run is None or run["id"] != run_id or _leaks(src, run):
        raise _Unreadable
    return run, await _history(app, src, run)


async def _history(app: FastAPI, src: _Source, run: dict[str, Any]) -> list[dict[str, str]]:
    conversation, created = run["conversationId"], run["createdAt"]
    if not conversation or not created:
        return []
    earlier: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(HISTORY_PAGES):
        params = {
            "limit": str(PAGE_MAX),
            "allUsers": "true",
            **({"cursor": cursor} if cursor else {}),
        }
        status, data = await _read(app, src, "/v1/runs", params)
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("runs"), list):
            break
        for raw in data["runs"][:PAGE_MAX]:
            r = clean_run(raw, LIST_FIELD_MAX)
            if (
                r is not None
                and r["id"] != run["id"]
                and r["conversationId"] == conversation
                and r["status"] == "succeeded"
                and r["createdAt"] is not None
                and r["createdAt"] < created
            ):
                earlier.append(r)
        cursor = _cursor(data.get("next_cursor"))
        if cursor is None or len(earlier) >= HISTORY_TURNS:
            break
    earlier.sort(key=lambda r: r["createdAt"])
    messages: list[dict[str, str]] = []
    for r in earlier[-HISTORY_TURNS:]:
        if r["input"] is not None:
            messages.append({"role": "user", "content": r["input"]})
        if r["output"] is not None:
            messages.append({"role": "assistant", "content": r["output"]})
    if _leaks(src, messages):
        return []
    return messages


# --- tasks (long-running agents) ------------------------------------------------------------

_TASK_USAGE = {
    "tokensIn": ("tokens_in", _count),
    "tokensOut": ("tokens_out", _count),
    "costUsd": ("cost_usd", _cost),
    "toolCalls": ("tool_calls", _count),
    "runningS": ("running_s", _cost),
}
_TASK_LIMITS = {
    "timeMinutes": ("time_minutes", _cost),
    "toolCalls": ("tool_calls", _count),
    "costUsd": ("cost_usd", _cost),
}
_TASK_PROGRESS = {
    "itemsDone": "items_done",
    "itemsTotal": "items_total",
    "planDone": "plan_done",
    "planTotal": "plan_total",
}
_TASK_TIMES = {"createdAt": "created_at", "startedAt": "started_at", "finishedAt": "finished_at"}


def _numbers(raw: Any, fields: dict[str, tuple[str, Any]]) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {name: check(raw.get(key)) for name, (key, check) in fields.items()}


def _short(value: Any, limit: int) -> str | None:
    return value if isinstance(value, str) and len(value) <= limit else None


def _id(value: Any) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= ID_MAX else None


def clean_task(raw: Any, max_bytes: int) -> dict[str, Any] | None:
    """One task in Zerolag's shape, or None when it has no usable id. Wrong types become
    null; `error`, `result` and the last note are cut to `max_bytes` (`truncated` says so)."""
    if not isinstance(raw, dict) or (task_id := _id(raw.get("id"))) is None:
        return None
    status, shape = raw.get("status"), raw.get("shape")
    out: dict[str, Any] = {
        "id": task_id,
        "status": status if status in TASK_STATUSES else None,
        "shape": shape if shape in TASK_SHAPES else None,
        **{name: _short(raw.get(key), 64) for name, key in _TASK_TIMES.items()},
        "usage": _numbers(raw.get("usage"), _TASK_USAGE),
        "limits": _numbers(raw.get("limits"), _TASK_LIMITS),
    }
    progress = raw.get("progress") if isinstance(raw.get("progress"), dict) else {}
    truncated = False
    note = progress.get("last_note")
    if isinstance(note, str):
        note, cut = _cut(note, max_bytes)
        truncated = truncated or cut
    out["progress"] = {
        **{name: _count(progress.get(key)) for name, key in _TASK_PROGRESS.items()},
        "lastNote": note if isinstance(note, str) else None,
    }
    for name in ("error", "result"):
        value = raw.get(name)
        text = value if isinstance(value, str) else (_text(value) if name == "result" else None)
        if text is not None:
            text, cut = _cut(text, max_bytes)
            truncated = truncated or cut
        out[name] = text
    out["truncated"] = truncated
    return out


def clean_item(raw: Any) -> dict[str, Any] | None:
    """One batch item, or None when it has no index."""
    if not isinstance(raw, dict) or (index := _count(raw.get("index"))) is None:
        return None
    out: dict[str, Any] = {"index": index, "status": _short(raw.get("status"), 16)}
    truncated = False
    for name in ("input", "result", "error"):
        value = raw.get(name)
        text = value if isinstance(value, str) else (_text(value) if name != "error" else None)
        if text is not None:
            text, cut = _cut(text, ITEM_FIELD_MAX)
            truncated = truncated or cut
        out[name] = text
    out["usage"] = _numbers(raw.get("usage"), _TASK_USAGE)
    out["truncated"] = truncated
    return out


def _clean_event(seq: str | None, kind: str | None, data: str) -> dict[str, Any] | None:
    """One server-sent event, or None when its id or type is unusable. Data that isn't JSON,
    or is over `EVENT_DATA_MAX`, becomes null (`truncated`)."""
    number = (
        _count(int(seq)) if seq and seq.isascii() and seq.isdigit() and len(seq) <= 15 else None
    )
    if number is None or not kind or len(kind) > EVENT_TYPE_MAX:
        return None
    parsed: Any = None
    truncated = len(data.encode("utf-8", "replace")) > EVENT_DATA_MAX
    if not truncated:
        try:
            parsed = json.loads(data) if data else None
        except (ValueError, RecursionError):
            truncated = True
    return {"seq": number, "type": kind, "data": parsed, "truncated": truncated}


def _parse_events(text: str) -> tuple[list[dict[str, Any]], bool]:
    """Complete events from SSE text, up to the first keep-alive comment (the stream had
    caught up with the task there), and whether one came."""
    events: list[dict[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        seq = kind = None
        data: list[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                return events, True
            name, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if name == "id":
                seq = value
            elif name == "event":
                kind = value
            elif name == "data":
                data.append(value)
        if seq is not None or kind is not None:
            event = _clean_event(seq, kind, "\n".join(data))
            if event is not None:
                events.append(event)
    return events, False


class _Scan:
    """Counts an event stream's complete blocks as bytes arrive, looking only at the new
    ones (never the whole buffer again): how many look like events, and whether a keep-alive
    comment came. `done` is the end of the last complete block."""

    def __init__(self) -> None:
        self.done = 0
        self.events = 0
        self.caught_up = False

    def feed(self, raw: bytearray, new: int) -> None:
        # A block ends at "\n\n": the only new ends are in the new bytes (and the byte before).
        start = max(self.done, len(raw) - new - 1)
        end = raw.rfind(b"\n\n", start)
        if end < 0 or self.caught_up:
            return
        for block in bytes(raw[self.done : end]).split(b"\n\n"):
            lines = block.split(b"\n")
            if any(line.startswith(b":") for line in lines):
                self.caught_up = True  # nothing after it is counted (or parsed)
                break
            if any(line.startswith((b"id:", b"event:")) for line in lines):
                self.events += 1
        self.done = end + 2


async def _read_events(app: FastAPI, src: _Source, task_id: str) -> tuple[list[dict], bool]:
    """Up to `EVENTS_MAX` of the task's events from its stream, and whether there may be
    more. Raises `_Unreadable` when the stream can't be read or echoes a secret."""
    url = f"{await app.state.target.url(src.container)}/v1/tasks/{task_id}/events"
    headers = {"Authorization": f"Bearer {src.key}", "Accept": "text/event-stream"}
    raw = bytearray()
    scan = _Scan()
    ended = False
    try:
        async with asyncio.timeout(EVENTS_TOTAL_S):
            async with agents._http(app, src.container).stream(
                "GET", url, headers=headers, timeout=agents.READ_TIMEOUT_S
            ) as r:
                if r.status_code != 200:
                    raise _Unreadable
                chunks = r.aiter_bytes()
                while True:
                    try:
                        async with asyncio.timeout(EVENTS_IDLE_S):
                            chunk = await anext(chunks)
                    except StopAsyncIteration:
                        ended = True
                        break
                    except TimeoutError:
                        break  # quiet: what has happened so far is all there is
                    raw += chunk
                    if len(raw) > EVENTS_MAX_BYTES:
                        break
                    scan.feed(raw, len(chunk))
                    if scan.caught_up or scan.events > EVENTS_MAX:
                        break
    except TimeoutError:
        pass  # read for long enough: keep what came
    except (httpx.HTTPError, RuntimeUnavailable) as e:
        log.warning("couldn't read the events of a task from %s: %r", src.container, e)
        raise _Unreadable from None
    if any(secret and secret.encode() in raw for secret in src.secrets):
        log.warning("agent %s echoed its key in a task's events; withheld", src.container)
        raise _Unreadable
    scan.feed(raw, len(raw) - scan.done)  # once more: a chunk may have been cut off above
    # Parsed once, at the end: only the complete blocks the scan has seen.
    events, caught_up = _parse_events(bytes(raw[: scan.done]).decode("utf-8", "replace"))
    more = len(events) > EVENTS_MAX or caught_up or not ended
    return events[:EVENTS_MAX], more


def _tasks_page(
    source: str | None, tasks: list, cursor: str | None, error: str | None = None
) -> dict:
    return {"source": source, "tasks": tasks, "nextCursor": cursor, "error": error}


TaskId = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


@router.get("/{project_id}/tasks")
async def list_tasks(
    request: Request,
    project: Owned,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
    cursor: Annotated[str | None, Query(pattern=CURSOR_PATTERN)] = None,
    status: Annotated[str | None, Query(pattern=TASK_STATUS_PATTERN)] = None,
) -> dict[str, Any]:
    src = await _source(request.app, project)
    if src is None:
        return _tasks_page(None, [], None)
    params = {
        "limit": str(limit),
        **({"cursor": cursor} if cursor else {}),
        **({"status": status} if status else {}),
    }
    try:
        code, data = await _read(request.app, src, "/v1/tasks", params)
    except _Unreadable:
        return _tasks_page(src.kind, [], None, UNREADABLE_MESSAGE)
    if code != 200 or not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        log.warning("agent %s sent an unreadable task list (%s)", src.container, code)
        return _tasks_page(src.kind, [], None, UNREADABLE_MESSAGE)
    tasks = [t for raw in data["tasks"][:limit] if (t := clean_task(raw, LIST_FIELD_MAX))]
    page = _tasks_page(src.kind, tasks, _cursor(data.get("next_cursor")))
    if _leaks(src, page):
        return _tasks_page(src.kind, [], None, UNREADABLE_MESSAGE)
    return _seen(request, page)


@router.get("/{project_id}/tasks/{task_id}")
async def get_task(task_id: TaskId, request: Request, project: Owned) -> dict[str, Any]:
    """The task, its first `ITEMS_MAX` items and up to `EVENTS_MAX` of its events."""
    app = request.app
    src = await _source(app, project)
    if src is None:
        raise HTTPException(status_code=409, detail=NO_TASK_SOURCE_MESSAGE)
    try:
        code, data = await _read(app, src, f"/v1/tasks/{task_id}")
        if code == 404:
            raise HTTPException(status_code=404, detail=NO_TASK_MESSAGE)
        task = clean_task(data, DETAIL_FIELD_MAX) if code == 200 else None
        if task is None or task["id"] != task_id:
            raise _Unreadable
        code, page = await _read(app, src, f"/v1/tasks/{task_id}/items", {"limit": str(ITEMS_MAX)})
        if code != 200 or not isinstance(page, dict) or not isinstance(page.get("items"), list):
            raise _Unreadable
        items = [i for raw in page["items"][:ITEMS_MAX] if (i := clean_item(raw))]
        events, more_events = await _read_events(app, src, task_id)
    except _Unreadable:
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE) from None
    out = {
        **task,
        "items": items,
        "itemsNextCursor": _cursor(page.get("next_cursor")),
        "events": events,
        "moreEvents": more_events,
    }
    if _leaks(src, out):
        raise HTTPException(status_code=502, detail=UNREADABLE_MESSAGE)
    return _seen(request, out)
