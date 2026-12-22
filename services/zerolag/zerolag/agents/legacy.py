"""Moving a container agent inside Zerolag: the run history, conversations, memories and
feedback a chat or io agent kept in its SQLite file (`/agent/data/runs.db` on its
`zl-data-<slug>` volume, the skeleton's `runs`, `conversations`, `memories` and `feedback`
tables) are copied into the project's deployed scope, ids and timestamps kept. Copied runs are
marked `runtime_version` `"container"` and carry the build the container served.

The file is read from the agent's container (`copy_from_container`, running or stopped) or,
when the container is gone, straight from its volume (`copy_from_volume`, only the agent's
own: its owner and project labels; through a container that is created from one of the
agent's images, else the API's own image, never started, and removed).

Every copy can be repeated. Runs are append-only: one already there is skipped. Before the
switch the container is the source of truth, so conversations, memories and feedback it
changed in place (a fact closed, feedback answered) overwrite the copies (`update=True`);
after the switch the native rows are, and a copy only adds what is missing (`update=False`).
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from zerolag.agents.models import NativeConversation, NativeFeedback, NativeMemory, NativeRun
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


NOTHING = CopyReport(0, 0, 0, 0)


async def copy_from_container(
    app: Any,
    project_id: str,
    container: str,
    build_id: str | None = None,
    *,
    update: bool = True,
) -> CopyReport:
    """Copy `container`'s history into `project_id`'s deployed scope. `build_id` is the build
    the container served (default: the record's `deployed_build_id`); `update` (before the
    switch) lets the container's changed rows overwrite their copies."""
    try:
        data = await app.state.target.read_file(container, LEGACY_DB)
    except Exception as e:  # Docker unreachable, the file too large, a daemon error
        log.warning("could not read %s's history: %r", container, e)
        raise LegacyUnreadable from e
    if data is None:
        log.warning("%s or its history file is missing", container)
        raise LegacyUnreadable
    return await _import(app, project_id, data, build_id, update, container)


async def copy_from_volume(
    app: Any, project_id: str, slug: str, build_id: str | None = None, *, update: bool = True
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
    for tag in tags:
        read = await _read_volume(app, volume, tag, owner_id, project_id)
        if read is not _NO_IMAGE:
            break
    else:
        own = await _own_image(app)
        read = (
            _NO_IMAGE if own is None else await _read_volume(app, volume, own, owner_id, project_id)
        )
    if read is _NO_IMAGE:
        log.warning("no image is left to read %s through (not even the API's own)", volume)
        raise LegacyUnreadable
    if read is None or read is NOTHING:
        return read
    assert isinstance(read, bytes)
    return await _import(app, project_id, read, build_id, update, volume)


_NO_IMAGE = object()


async def _read_volume(
    app: Any, volume: str, image: str, owner_id: str, project_id: str
) -> bytes | CopyReport | object | None:
    """The history file's bytes, `NOTHING` (no file on the volume), None (no such volume of
    this agent's) or `_NO_IMAGE` (that image isn't here)."""
    try:
        data = await app.state.target.read_volume_file(
            volume, LEGACY_DB, image, owner_id=owner_id, project_id=project_id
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
            for m in (NativeRun, NativeConversation, NativeMemory, NativeFeedback)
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
    app: Any, project_id: str, data: bytes, build_id: str | None, update: bool, source: str
) -> CopyReport:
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
