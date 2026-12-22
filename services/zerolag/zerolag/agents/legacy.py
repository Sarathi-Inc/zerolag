"""Moving a container agent inside Zerolag: the run history, conversations, memories and
feedback a chat or io agent kept in its container's SQLite file (`/agent/data/runs.db`, the
skeleton's `runs`, `conversations`, `memories` and `feedback` tables) are copied into the
project's deployed scope, ids and timestamps kept. Copied runs are marked `runtime_version`
`"container"` and carry the build the container served.

The copy is idempotent: a row already in the deployed scope is skipped, so a copy can be
repeated (the deploy copies once more after the container stops, for runs made meanwhile).
When the file can't be read (the container is gone, Docker isn't reachable, the file is
missing, too large or not SQLite), `LegacyUnreadable` is raised and nothing is half-moved
that a retry wouldn't finish.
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

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from zerolag.agents.models import NativeConversation, NativeFeedback, NativeMemory, NativeRun
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable

log = logging.getLogger(__name__)

LEGACY_DB = "/agent/data/runs.db"
CONTAINER_VERSION = "container"
MOVE_FAILED_MESSAGE = "This agent's history couldn't be moved yet. Try again later."
BATCH = 500  # rows per INSERT (well under Postgres' parameter limit)
_RUN_STATUSES = ("succeeded", "failed")


class LegacyUnreadable(RuntimeUnavailable):
    """The container's history can't be read now; the deploy must not go ahead without it."""

    def __init__(self, message: str = MOVE_FAILED_MESSAGE) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class CopyReport:
    """Rows copied (rows already there are not counted)."""

    runs: int
    conversations: int
    memories: int
    feedback: int


async def copy_from_container(
    app: Any, project_id: str, container: str, build_id: str | None = None
) -> CopyReport:
    """Copy `container`'s history into `project_id`'s deployed scope. `build_id` is the build
    the container served (default: the record's `deployed_build_id`)."""
    try:
        data = await app.state.target.read_file(container, LEGACY_DB)
    except Exception as e:  # Docker unreachable, the file too large, a daemon error
        log.warning("could not read %s's history: %r", container, e)
        raise LegacyUnreadable from e
    if data is None:
        log.warning("%s or its history file is missing", container)
        raise LegacyUnreadable
    try:
        tables = await asyncio.to_thread(_read_sqlite, data)
    except (sqlite3.Error, ValueError, TypeError) as e:
        log.warning("%s's history file can't be read: %r", container, e)
        raise LegacyUnreadable from e
    scope = {"project_id": project_id, "env": "deployed", "session": ""}
    try:
        async with app.state.sessionmaker() as s:
            if build_id is None:
                build_id = await s.scalar(
                    select(AgentRuntime.deployed_build_id).where(
                        AgentRuntime.project_id == project_id
                    )
                )
            report = CopyReport(
                runs=await _copy(s, NativeRun, scope, _runs(tables["runs"], scope, build_id)),
                conversations=await _copy(
                    s, NativeConversation, scope, _conversations(tables["conversations"], scope)
                ),
                memories=await _copy(s, NativeMemory, scope, _memories(tables["memories"], scope)),
                feedback=await _copy(
                    s, NativeFeedback, scope, _feedback(tables["feedback"], scope)
                ),
            )
            await s.commit()
    except (DBAPIError, ValueError, TypeError) as e:  # a row Postgres won't take
        log.warning("could not copy %s's history: %r", container, e)
        raise LegacyUnreadable from e
    log.info("copied %s's history into %s: %s", container, project_id, report)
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


async def _copy(s: Any, model: Any, scope: dict, rows: list[dict[str, Any]]) -> int:
    """Insert the rows whose id the scope doesn't hold yet, in order; any other clash (the
    same user's feedback on a run made meanwhile) is skipped too. Returns the rows added."""
    if not rows:
        return 0
    have = set(
        await s.scalars(
            select(model.id).where(
                model.project_id == scope["project_id"],
                model.env == scope["env"],
                model.session == scope["session"],
            )
        )
    )
    fresh = [r for r in rows if r["id"] not in have]
    added = 0
    for start in range(0, len(fresh), BATCH):
        batch = fresh[start : start + BATCH]
        result = await s.execute(
            insert(model).values(batch).on_conflict_do_nothing().returning(model.id)
        )
        added += len(result.all())
    return added
