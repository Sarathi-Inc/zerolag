"""Moving a container agent inside Zerolag: the run history, conversations, memories and
feedback a chat or io agent kept in its SQLite file (`/agent/data/runs.db` on its
`zl-data-<slug>` volume, the skeleton's `runs`, `conversations`, `memories` and `feedback`
tables) are copied into the project's deployed scope, ids and timestamps kept. Copied runs are
marked `runtime_version` `"container"` and carry the build the container served.

A task agent's tasks (kind `tasks`: `/agent/data/tasks.db`, the task template's `tasks`,
`task_events`, `task_items`, `task_turns`, `task_notes` and `webhook_deliveries`) are copied
the same way into the `native_task*` tables: task ids, event numbers and times kept (the
other tables' own row ids are Zerolag's). Finished tasks are copied as they are; a task still
queued or running there ends `interrupted` with the update sentence (`INTERRUPTED_UPDATE`)
when it is copied, and its ending (final event, skipped items, webhook) is written inside
Zerolag once the container is stopped and fully copied (`end_interrupted`). Its DBOS file
(`dbos.sqlite`) isn't copied: nothing resumes a container's workflow.

The file is read from the agent's container (`copy_from_container`, running or stopped) or,
when the container is gone, straight from its volume (`copy_from_volume`, only the agent's
own: its owner and project labels; through a container that is created from one of the
agent's images, else the API's own image, never started, and removed).

Every copy can be repeated. Runs are append-only: one already there is skipped. Before the
switch the container is the source of truth, so conversations, memories and feedback it
changed in place (a fact closed, feedback answered) overwrite the copies (`update=True`);
after the switch the native rows are, and a copy only adds what is missing (`update=False`).
A task, with `update`, is copied again whole (its row and every row hanging off it) until
Zerolag has written its ending: from then on no copy changes it.
When the history can't be read (the container and volume gone, Docker unreachable, the file
too large or not the skeleton's), `LegacyUnreadable` is raised and nothing is half-moved that
a retry wouldn't finish.
"""

import asyncio
import json
import logging
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy import update as update_rows
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from zerolag.agents.models import (
    NativeConversation,
    NativeFeedback,
    NativeMemory,
    NativeRun,
    NativeTask,
    NativeTaskEvent,
    NativeTaskItem,
    NativeTaskNote,
    NativeTaskTurn,
    NativeWebhookDelivery,
)
from zerolag.agents.task.messages import INTERRUPTED_UPDATE
from zerolag.agents.task.store import END_KEY, TERMINAL
from zerolag.builder.models import Project
from zerolag.generate.models import Build
from zerolag.runtime import images
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import (
    AGENT_DATA,
    ImageMissing,
    RuntimeUnavailable,
    VolumeFileMissing,
    volume_name,
)

log = logging.getLogger(__name__)

LEGACY_DB = f"{AGENT_DATA}/runs.db"
TASKS_DB = f"{AGENT_DATA}/tasks.db"  # a task agent's (kind `tasks`)
FILES = {"runs": LEGACY_DB, "tasks": TASKS_DB}
CONTAINER_VERSION = "container"
MOVE_FAILED_MESSAGE = "This agent's history couldn't be moved yet. Try again later."
BATCH = 500  # rows per INSERT (well under Postgres' parameter limit)
IMAGE_TRIES = 20  # the agent's images tried, newest builds first, to read its volume
# A `build_id` saying the container's build isn't known (a startup retry after the switch):
# its runs are copied with no build, never the record's (by then the native one).
UNKNOWN_BUILD = ""
_RUN_STATUSES = ("succeeded", "failed")
_SCOPE = ("project_id", "env", "session", "id")


class LegacyUnreadable(RuntimeUnavailable):
    """The container's history can't be read now; the deploy must not go ahead without it."""

    def __init__(self, message: str = MOVE_FAILED_MESSAGE) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class CopyReport:
    """Rows added, or (with `update`) changed; rows already the same are not counted."""

    runs: int
    conversations: int
    memories: int
    feedback: int
    tasks: int = 0  # a task agent's tasks added or changed
    interrupted: int = 0  # of those, the ones still queued or running there


NOTHING = CopyReport(0, 0, 0, 0)


async def copy_from_container(
    app: Any,
    project_id: str,
    container: str,
    build_id: str | None = None,
    *,
    update: bool = True,
    kind: str = "runs",
) -> CopyReport:
    """Copy `container`'s history into `project_id`'s deployed scope. `build_id` is the build
    the container served (default: the record's `deployed_build_id`); `update` (before the
    switch) lets the container's changed rows overwrite their copies; `kind` is `runs` (a
    chat or io agent's runs.db) or `tasks` (a task agent's tasks.db)."""
    data = await _container_file(app, container, kind)
    return await _import(app, project_id, data, build_id, update, container, kind)


async def _container_file(app: Any, container: str, kind: str) -> bytes:
    try:
        data = await app.state.target.read_file(container, FILES[kind])
    except Exception as e:  # Docker unreachable, the file too large, a daemon error
        log.warning("could not read %s's history: %r", container, e)
        raise LegacyUnreadable from e
    if data is None:
        log.warning("%s or its history file is missing", container)
        raise LegacyUnreadable
    return data


async def unfinished_tasks(app: Any, container: str) -> int:
    """How many tasks a task container still has queued or running (its tasks.db, read
    now). `LegacyUnreadable` when the file can't be read."""
    data = await _container_file(app, container, "tasks")
    try:
        return await asyncio.to_thread(_count_unfinished, data)
    except (sqlite3.Error, ValueError, TypeError) as e:
        log.warning("%s's tasks file can't be read: %r", container, e)
        raise LegacyUnreadable from e


async def copy_from_volume(
    app: Any,
    project_id: str,
    slug: str,
    build_id: str | None = None,
    *,
    update: bool = True,
    kind: str = "runs",
) -> CopyReport | None:
    """Copy the history on the agent's `zl-data-<slug>` volume (its container is gone). None
    when there is no such volume of Zerolag's, or the project is gone: there is nothing to
    move. A volume labelled as another project's is never read (`LegacyUnreadable`); its owner
    label is not checked (a handed-over agent's volume keeps its giver's).
    A volume without the file holds no history (`NOTHING`). The volume is read through one of
    the agent's own images that is still there, else the API's own image (the container is
    never started: any local image will do; none is pulled); with neither,
    `LegacyUnreadable`."""
    volume = volume_name(slug)
    owner_id, tags = await _volume_source(app, project_id, slug, build_id)
    if owner_id is None:
        return None  # the project is gone: there is no agent to move it into
    path = FILES[kind]
    for tag in tags:
        read = await _read_volume(app, volume, path, tag, owner_id, project_id)
        if read is not _NO_IMAGE:
            break
    else:
        own = await _own_image(app)
        read = (
            _NO_IMAGE
            if own is None
            else await _read_volume(app, volume, path, own, owner_id, project_id)
        )
    if read is _NO_IMAGE:
        log.warning("no image is left to read %s through (not even the API's own)", volume)
        raise LegacyUnreadable
    if read is None or read is NOTHING:
        return read
    assert isinstance(read, bytes)
    return await _import(app, project_id, read, build_id, update, volume, kind)


_NO_IMAGE = object()


async def _read_volume(
    app: Any, volume: str, path: str, image: str, owner_id: str, project_id: str
) -> bytes | CopyReport | object | None:
    """The history file's bytes, `NOTHING` (no file on the volume), None (no such volume of
    this agent's) or `_NO_IMAGE` (that image isn't here)."""
    try:
        data = await app.state.target.read_volume_file(
            volume, path, image, owner_id=owner_id, project_id=project_id
        )
    except ImageMissing:
        return _NO_IMAGE
    except VolumeFileMissing:
        return NOTHING
    except Exception as e:  # Docker unreachable, the file too large, a daemon error
        log.warning("could not read %s: %r", volume, e)
        raise LegacyUnreadable from e
    return data


async def _own_image(app: Any) -> str | None:
    """The API's own image: `ZEROLAG_API_IMAGE`, else the one its container runs."""
    configured = getattr(app.state.settings, "api_image", "")
    if configured:
        return configured
    try:
        return await app.state.target.own_image()
    except Exception as e:  # noqa: BLE001 - Docker unreachable: no fallback image
        log.warning("could not find the API's own image: %r", e)
        return None


async def has_deployed_rows(app: Any, project_id: str) -> bool:
    """Whether the deployed scope holds any of the agent's data yet."""
    async with app.state.sessionmaker() as s:
        clauses = [
            exists().where(m.project_id == project_id, m.env == "deployed", m.session == "")
            for m in (NativeRun, NativeConversation, NativeMemory, NativeFeedback, NativeTask)
        ]
        return bool(await s.scalar(select(or_(*clauses))))


async def _volume_source(
    app: Any, project_id: str, slug: str, build_id: str | None
) -> tuple[str | None, list[str]]:
    """(the agent's owner, None when its project is gone; the agent's images to try: the
    given build's, then its newest ready builds')."""
    async with app.state.sessionmaker() as s:
        owner_id = await s.scalar(select(Project.owner_id).where(Project.id == project_id))
        if build_id is None:
            build_id = await s.scalar(
                select(AgentRuntime.deployed_build_id).where(AgentRuntime.project_id == project_id)
            )
        recent = list(
            await s.scalars(
                select(Build.id)
                .where(Build.project_id == project_id, Build.status == "ready")
                .order_by(Build.created_at.desc())
                .limit(IMAGE_TRIES)
            )
        )
    ids = ([build_id] if build_id else []) + recent
    return owner_id, [images.image_tag(slug, b) for b in dict.fromkeys(ids)][:IMAGE_TRIES]


async def _import(
    app: Any,
    project_id: str,
    data: bytes,
    build_id: str | None,
    update: bool,
    source: str,
    kind: str = "runs",
) -> CopyReport:
    if kind == "tasks":
        return await _import_tasks(app, project_id, data, build_id, update, source)
    try:
        tables = await asyncio.to_thread(_read_sqlite, data)
    except (sqlite3.Error, ValueError, TypeError) as e:
        log.warning("%s's history file can't be read: %r", source, e)
        raise LegacyUnreadable from e
    scope = {"project_id": project_id, "env": "deployed", "session": ""}
    try:
        async with app.state.sessionmaker() as s:
            if build_id == UNKNOWN_BUILD:
                build_id = None
            elif build_id is None:
                build_id = await s.scalar(
                    select(AgentRuntime.deployed_build_id).where(
                        AgentRuntime.project_id == project_id
                    )
                )
            report = CopyReport(
                runs=await _copy(s, NativeRun, _runs(tables["runs"], scope, build_id), False),
                conversations=await _copy(
                    s, NativeConversation, _conversations(tables["conversations"], scope), update
                ),
                memories=await _copy(s, NativeMemory, _memories(tables["memories"], scope), update),
                feedback=await _copy(
                    s, NativeFeedback, _feedback(tables["feedback"], scope), update
                ),
            )
            await s.commit()
    except (DBAPIError, KeyError, ValueError, TypeError) as e:  # not the skeleton's rows
        log.warning("could not copy %s's history: %r", source, e)
        raise LegacyUnreadable from e
    log.info("copied %s's history into %s: %s", source, project_id, report)
    return report


# --- reading the SQLite file ----------------------------------------------------------------


def _read_sqlite(data: bytes) -> dict[str, list[dict[str, Any]]]:
    """Every row of the four tables (a table an older agent never made reads as empty)."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "runs.db"
        path.write_bytes(data)
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            db.row_factory = sqlite3.Row
            present = {
                r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            out: dict[str, list[dict[str, Any]]] = {}
            for table, order in (
                ("runs", "seq"),
                ("conversations", "rowid"),
                ("memories", "rowid"),
                ("feedback", "rowid"),
            ):
                if table not in present:
                    out[table] = []
                    continue
                rows = db.execute(f"SELECT * FROM {table} ORDER BY {order}")
                out[table] = [dict(r) for r in rows]
            return out
        finally:
            db.close()


def _when(value: Any) -> datetime | None:
    """SQLite keeps SQLAlchemy's datetimes as text without a zone; they are all UTC."""
    if value is None:
        return None
    moment = datetime.fromisoformat(str(value))
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _json_text(value: Any) -> str | None:
    """A JSON column as text: kept as stored when it is JSON, else encoded."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            json.loads(value)
        except ValueError:
            return json.dumps(value, ensure_ascii=False)
        return value
    return json.dumps(value, ensure_ascii=False)


def _runs(rows: list[dict], scope: dict, build_id: str | None) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        status = r.get("status")
        out.append(
            {
                **scope,
                "id": r["id"],
                "created_at": _when(r["created_at"]),
                "status": status if status in _RUN_STATUSES else "failed",
                "input_json": _json_text(r.get("input")) or "null",
                "output": r.get("output"),
                "model": r.get("model"),
                "input_tokens": r.get("input_tokens"),
                "output_tokens": r.get("output_tokens"),
                "latency_ms": r.get("latency_ms"),
                "error": r.get("error"),
                "conversation_id": r.get("conversation_id"),
                "user_id": r.get("user_id"),
                "tool_calls_json": _json_text(r.get("tool_calls")),
                "build_id": build_id,
                "runtime_version": CONTAINER_VERSION,
            }
        )
    return out


def _conversations(rows: list[dict], scope: dict) -> list[dict[str, Any]]:
    return [
        {**scope, "id": r["id"], "created_at": _when(r["created_at"]), "user_id": r.get("user_id")}
        for r in rows
    ]


def _memories(rows: list[dict], scope: dict) -> list[dict[str, Any]]:
    return [
        {
            **scope,
            "id": r["id"],
            "user_id": r["user_id"],
            "text": r["text"],
            "status": r["status"],
            "created_at": _when(r["created_at"]),
            "updated_at": _when(r.get("updated_at") or r["created_at"]),
            "closed_at": _when(r.get("closed_at")),
            "replaces_id": r.get("replaces_id"),
        }
        for r in rows
    ]


def _feedback(rows: list[dict], scope: dict) -> list[dict[str, Any]]:
    return [
        {
            **scope,
            "id": r["id"],
            "run_id": r["run_id"],
            "user_id": r.get("user_id"),
            "user_key": r.get("user_key") or r.get("user_id") or "",
            "rating": r["rating"],
            "correction": r.get("correction"),
            "status": r.get("status") or "received",
            "status_note": r.get("status_note"),
            "created_at": _when(r["created_at"]),
            "updated_at": _when(r.get("updated_at") or r["created_at"]),
        }
        for r in rows
    ]


# --- writing into the deployed scope --------------------------------------------------------


async def _copy(s: Any, model: Any, rows: list[dict[str, Any]], update: bool) -> int:
    """Insert the rows, in order. A row already there is skipped, or with `update` overwritten
    where it differs (a run, append-only, never is); any other clash (the same user's
    feedback on a run, made meanwhile) is skipped. Returns the rows added or changed."""
    if not rows:
        return 0
    touched = 0
    for start in range(0, len(rows), BATCH):
        batch = rows[start : start + BATCH]
        stmt = insert(model).values(batch)
        if update:
            changing = [c for c in batch[0] if c not in _SCOPE]
            stmt = stmt.on_conflict_do_update(
                index_elements=list(_SCOPE),
                set_={c: stmt.excluded[c] for c in changing},
                where=or_(
                    *(getattr(model, c).is_distinct_from(stmt.excluded[c]) for c in changing)
                ),
            )
        else:
            stmt = stmt.on_conflict_do_nothing()
        result = await s.execute(stmt.returning(model.id))
        touched += len(result.all())
    return touched


# --- a task agent's tasks -------------------------------------------------------------------

_TASK_TABLES = (
    ("tasks", "seq"),
    ("task_events", "id"),
    ("task_items", 'task_id, "index"'),
    ("task_turns", "id"),
    ("task_notes", "id"),
    ("webhook_deliveries", "id"),
)
# A copied task's own columns: everything but its scope and id (compared to tell a change).
_TASK_COLUMNS = (
    "shape", "status", "input", "instruction", "limits", "tokens_in", "tokens_out", "cost_usd",
    "tool_calls", "running_s", "counted_until", "event_seq", "result", "error", "workflow_id",
    "app_version", "webhook_url", "idempotency_key", "plan_snapshot", "build_id",
    "runtime_version", "created_at", "started_at", "finished_at",
)  # fmt: skip


def _read_tasks_sqlite(data: bytes) -> dict[str, list[dict[str, Any]]]:
    """Every row of the task template's six tables (one an older agent never made reads as
    empty)."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "tasks.db"
        path.write_bytes(data)
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            db.row_factory = sqlite3.Row
            present = {
                r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            out: dict[str, list[dict[str, Any]]] = {}
            for table, order in _TASK_TABLES:
                if table not in present:
                    out[table] = []
                    continue
                out[table] = [
                    dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY {order}")
                ]
            return out
        finally:
            db.close()


def _count_unfinished(data: bytes) -> int:
    tasks = _read_tasks_sqlite(data)["tasks"]
    return sum(1 for t in tasks if t.get("status") not in TERMINAL)


def _value(raw: Any) -> Any:
    """A JSON column as the template stored it (text on SQLite; SQL NULL is None)."""
    return json.loads(raw) if isinstance(raw, str) else raw


@dataclass
class _Existing:
    seq: int
    status: str
    finished_at: datetime | None
    ended: bool  # its final event is stored inside Zerolag: no copy changes it


def _task_values(
    r: dict[str, Any],
    scope: dict[str, str],
    build_id: str | None,
    events: list[dict[str, Any]],
    existing: _Existing | None,
    now: datetime,
) -> dict[str, Any]:
    """A container's task as a `native_tasks` row; one still queued or running ends
    `interrupted` with the update sentence (at the time of its first copy)."""
    status = r["status"]
    ended = status in TERMINAL
    if ended:
        finished = _when(r.get("finished_at"))
    elif existing is not None and existing.status == "interrupted" and existing.finished_at:
        finished = existing.finished_at  # copied before: the same ending
    else:
        finished = now
    event_seq = r.get("event_seq")
    if event_seq is None:  # an agent made before the counter: its last event's number
        event_seq = max((e["seq"] for e in events), default=0)
    return {
        **scope,
        "id": r["id"],
        "shape": r["shape"],
        "status": status if ended else "interrupted",
        "input": _value(r.get("input")),
        "instruction": r.get("instruction"),
        "limits": _value(r.get("limits")),
        "tokens_in": r.get("tokens_in") or 0,
        "tokens_out": r.get("tokens_out") or 0,
        "cost_usd": r.get("cost_usd") or 0.0,
        "tool_calls": r.get("tool_calls") or 0,
        "running_s": r.get("running_s") or 0.0,
        "counted_until": r.get("counted_until"),
        "event_seq": int(event_seq),
        "result": _value(r.get("result")),
        "error": r.get("error") if ended else INTERRUPTED_UPDATE,
        "workflow_id": r.get("workflow_id"),
        "app_version": r.get("app_version"),
        "webhook_url": r.get("webhook_url"),
        "idempotency_key": r.get("idempotency_key"),
        "plan_snapshot": _value(r.get("plan_snapshot")),
        "build_id": build_id,
        "runtime_version": CONTAINER_VERSION,
        "created_at": _when(r["created_at"]),
        "started_at": _when(r.get("started_at")),
        "finished_at": finished,
    }


_CHILD_TABLES = ("task_events", "task_items", "task_turns", "task_notes", "webhook_deliveries")


def _by_task(tables: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, list[dict]]]:
    """Each child table's rows, grouped by their task (in the container's order)."""
    out: dict[str, dict[str, list[dict]]] = {t: {} for t in _CHILD_TABLES}
    for table in _CHILD_TABLES:
        for r in tables[table]:
            out[table].setdefault(r["task_id"], []).append(r)
    return out


def _children(
    grouped: dict[str, dict[str, list[dict]]], task_id: str, pk: int
) -> list[tuple[Any, list[dict[str, Any]]]]:
    """The rows hanging off one task, in the container's order (their row ids are made
    here)."""

    def of(table: str) -> list[dict[str, Any]]:
        return grouped[table].get(task_id, [])

    return [
        (
            NativeTaskEvent,
            [
                {"task_pk": pk, "seq": e["seq"], "type": e["type"], "key": e.get("key"),
                 "data": _value(e.get("data")), "at": _when(e["at"])}
                for e in of("task_events")
            ],
        ),
        (
            NativeTaskItem,
            [
                {"task_pk": pk, "index": i["index"], "input": _value(i.get("input")),
                 "status": i.get("status") or "queued", "result": _value(i.get("result")),
                 "error": i.get("error"), "usage": _value(i.get("usage"))}
                for i in of("task_items")
            ],
        ),
        (
            NativeTaskTurn,
            [
                {"task_pk": pk, "step_key": t["step_key"], "messages": _value(t.get("messages")),
                 "at": _when(t["at"])}
                for t in of("task_turns")
            ],
        ),
        (
            NativeTaskNote,
            [
                {"task_pk": pk, "kind": n.get("kind") or "note", "text": n["text"],
                 "status": n.get("status"), "sources": _value(n.get("sources")),
                 "at": _when(n["at"])}
                for n in of("task_notes")
            ],
        ),
        (
            NativeWebhookDelivery,
            [
                {"task_pk": pk, "event": d["event"], "webhook_id": d["webhook_id"],
                 "attempt": d.get("attempt") or 1, "status_code": d.get("status_code"),
                 "at": _when(d["at"]), "next_at": _when(d.get("next_at"))}
                for d in of("webhook_deliveries")
            ],
        ),
    ]  # fmt: skip


async def _import_tasks(
    app: Any, project_id: str, data: bytes, build_id: str | None, update: bool, source: str
) -> CopyReport:
    try:
        tables = await asyncio.to_thread(_read_tasks_sqlite, data)
    except (sqlite3.Error, ValueError, TypeError) as e:
        log.warning("%s's tasks file can't be read: %r", source, e)
        raise LegacyUnreadable from e
    scope = {"project_id": project_id, "env": "deployed", "session": ""}
    try:
        async with app.state.sessionmaker() as s:
            if build_id == UNKNOWN_BUILD:
                build_id = None
            elif build_id is None:
                build_id = await s.scalar(
                    select(AgentRuntime.deployed_build_id).where(
                        AgentRuntime.project_id == project_id
                    )
                )
            touched, interrupted = await _copy_tasks(s, tables, scope, build_id, update)
            await s.commit()
    except (DBAPIError, KeyError, ValueError, TypeError) as e:  # not the template's rows
        log.warning("could not copy %s's tasks: %r", source, e)
        raise LegacyUnreadable from e
    report = CopyReport(0, 0, 0, 0, tasks=touched, interrupted=interrupted)
    log.info("copied %s's tasks into %s: %s", source, project_id, report)
    return report


def _in_scope(scope: dict[str, str]) -> list[Any]:
    return [
        NativeTask.project_id == scope["project_id"],
        NativeTask.env == scope["env"],
        NativeTask.session == scope["session"],
    ]


async def _copy_tasks(
    s: Any,
    tables: dict[str, list[dict[str, Any]]],
    scope: dict[str, str],
    build_id: str | None,
    update: bool,
) -> tuple[int, int]:
    """Add the container's tasks that aren't here yet, each with every row hanging off it;
    with `update`, also copy again (row and children, replaced) each one Zerolag hasn't
    written the ending of. (tasks added or changed, of which still unfinished there)."""
    rows = tables["tasks"]
    if not rows:
        return 0, 0
    ids = [r["id"] for r in rows]
    has_end = exists().where(
        and_(NativeTaskEvent.task_pk == NativeTask.seq, NativeTaskEvent.key == END_KEY)
    )
    found = await s.execute(
        select(NativeTask, has_end).where(*_in_scope(scope), NativeTask.id.in_(ids))
    )
    current = {t.id: (t, bool(ended)) for t, ended in found.all()}
    # An idempotency key a task made inside Zerolag took meanwhile stays with that task.
    keys = [r["idempotency_key"] for r in rows if r.get("idempotency_key")]
    taken = (
        dict(
            (
                await s.execute(
                    select(NativeTask.idempotency_key, NativeTask.id).where(
                        *_in_scope(scope), NativeTask.idempotency_key.in_(keys)
                    )
                )
            ).all()
        )
        if keys
        else {}
    )
    now = datetime.now(UTC)
    grouped = _by_task(tables)
    touched = interrupted = 0
    for r in rows:
        events = grouped["task_events"].get(r["id"], [])
        have = current.get(r["id"])
        existing = (
            _Existing(have[0].seq, have[0].status, have[0].finished_at, have[1]) if have else None
        )
        if existing is not None and (existing.ended or not update):
            # Not copied again, but its webhook may have been tried again there since.
            await _add_deliveries(s, grouped, r["id"], existing.seq)
            continue
        values = _task_values(r, scope, build_id, events, existing, now)
        if taken.get(values["idempotency_key"], r["id"]) != r["id"]:
            values["idempotency_key"] = None
        if existing is None:
            pk = await s.scalar(insert(NativeTask).values(values).returning(NativeTask.seq))
            changed = True
        else:
            pk = existing.seq
            old = have[0]
            changed = any(getattr(old, c) != values[c] for c in _TASK_COLUMNS)
            if changed:
                await s.execute(
                    update_rows(NativeTask)
                    .where(NativeTask.seq == pk)
                    .values({c: values[c] for c in _TASK_COLUMNS})
                )
            for model in (
                NativeTaskEvent,
                NativeTaskItem,
                NativeTaskTurn,
                NativeTaskNote,
                NativeWebhookDelivery,
            ):
                await s.execute(delete(model).where(model.task_pk == pk))
        for model, children in _children(grouped, r["id"], pk):
            for start in range(0, len(children), BATCH):
                await s.execute(insert(model).values(children[start : start + BATCH]))
        if changed:
            touched += 1
            interrupted += int(r["status"] not in TERMINAL)
    return touched, interrupted


async def _add_deliveries(
    s: Any, grouped: dict[str, dict[str, list[dict]]], task_id: str, pk: int
) -> None:
    """The container's delivery attempts of this task that aren't here yet (by event and
    attempt, as `add_delivery` dedupes them)."""
    [(_, rows)] = [c for c in _children(grouped, task_id, pk) if c[0] is NativeWebhookDelivery]
    if not rows:
        return
    have = set(
        (
            await s.execute(
                select(NativeWebhookDelivery.event, NativeWebhookDelivery.attempt).where(
                    NativeWebhookDelivery.task_pk == pk
                )
            )
        ).all()
    )
    missing = [r for r in rows if (r["event"], r["attempt"]) not in have]
    if missing:
        await s.execute(insert(NativeWebhookDelivery).values(missing))


async def end_interrupted(app: Any, project_id: str) -> int:
    """Write the ending of the agent's copied tasks that a move ended `interrupted`: their
    final event, their unfinished items skipped and their webhook (sent once, from inside
    Zerolag, signed with the agent's secret). Run once the container is stopped and its
    tasks fully copied; a task already ended so is left alone. How many were ended."""
    from zerolag.agents.task import durable  # lazy: the runtime imports much

    has_end = exists().where(
        and_(NativeTaskEvent.task_pk == NativeTask.seq, NativeTaskEvent.key == END_KEY)
    )
    scope = {"project_id": project_id, "env": "deployed", "session": ""}
    async with app.state.sessionmaker() as s:
        q = (
            select(NativeTask)
            .where(
                *_in_scope(scope),
                NativeTask.runtime_version == CONTAINER_VERSION,
                NativeTask.status == "interrupted",
                ~has_end,
            )
            .order_by(NativeTask.seq)
        )
        found = list((await s.scalars(q)).all())
    ended = 0
    for task in found:
        try:
            await durable.end_outside(app, task, "interrupted", task.error or INTERRUPTED_UPDATE)
            ended += 1
        except Exception:
            log.exception("could not end a moved task")
    return ended


async def resume_webhooks(app: Any, project_id: str) -> int:
    """Start again the webhooks the container still owed for the tasks it finished: a copied
    ended task with a webhook URL, ended within the retry window, with no answered (2xx)
    delivery (one retrying, one in flight, or none tried yet). Nothing in the container
    resumes them now. The delivery starts again at attempt 1 with the same `webhook-id`
    (`{task_id}:{event}`), so a receiver that got an earlier one dedupes; one whose delivery
    workflow exists here already (the ending of a moved task) is left alone. Run with
    `end_interrupted`. How many were started."""
    from zerolag.agents.task import durable  # lazy: the runtime imports much

    since = datetime.now(UTC) - timedelta(seconds=sum(durable.WEBHOOK_BACKOFF_S))
    answered = exists().where(
        and_(
            NativeWebhookDelivery.task_pk == NativeTask.seq,
            NativeWebhookDelivery.status_code >= 200,
            NativeWebhookDelivery.status_code < 300,
        )
    )
    scope = {"project_id": project_id, "env": "deployed", "session": ""}
    async with app.state.sessionmaker() as s:
        q = (
            select(NativeTask)
            .where(
                *_in_scope(scope),
                NativeTask.runtime_version == CONTAINER_VERSION,
                NativeTask.status.in_(TERMINAL),
                NativeTask.webhook_url.is_not(None),
                NativeTask.finished_at >= since,
                ~answered,
            )
            .order_by(NativeTask.seq)
        )
        found = list((await s.scalars(q)).all())
    started = 0
    for task in found:
        ctx = durable.TaskCtx(
            task.id, durable.scope_of(task), "", task.build_id, durable.store_of(app, task)
        )
        try:
            await durable.start_webhook(app, ctx, task.id, task.status)  # deduped by its id
            started += 1
        except Exception:
            log.exception("could not start a moved task's webhook")
    return started
