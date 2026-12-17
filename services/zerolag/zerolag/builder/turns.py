"""Builder turns a personal token starts, run in the background.

The Studio runs a turn inside its request (`routes._turn`); a token's turn is a `BuilderTurn`
row the caller polls. `start` refuses while the project is busy (a Studio turn holds its lock,
a build runs, or another token turn is queued or running), past `TURNS_PER_HOUR` for the
token, and hands back the turn of a repeated idempotency key (per token, for 24 hours). It
commits the row, then runs `loop.run_turn` detached: the person's message carries `via` (the
Studio shows it as the author line), and the turn's model calls count on the token.

`view` reads the turn's outcome back from the project: the builder's replies after the
person's message, its open question, a new plan version, and whether it declined.

A turn left `queued` or `running` by a restart, or running for over 30 minutes, ends `failed`
with `STOPPED` (`recover` at startup, `sweep` every minute). Assumes a single API process,
as `generate.build.recover_interrupted` does.
"""

import asyncio
import contextvars
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import exists, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.builder.loop import TurnError, run_turn, turn_running
from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.builder.tools import DECLINE_HEADING
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken

log = logging.getLogger(__name__)

BUSY = "The builder is busy with this agent."
TOO_MANY_TURNS = "This token has used its 10 builder turns this hour. Try again later."
STOPPED = "The builder stopped before it finished. Send the message again."

TURNS_PER_HOUR = 10
IDEMPOTENCY_WINDOW = timedelta(hours=24)
STUCK_AFTER = timedelta(minutes=30)
OPEN = ("queued", "running")
VIA = "From outside · {name}"
TICK = "builder_turns_sweep"
EVERY_MINUTE = "* * * * *"

# This process's running turns, by turn id (so they are kept alive and can be stopped).
_tasks: dict[str, asyncio.Task[None]] = {}


async def token_turn_open(db: AsyncSession, project_id: str) -> bool:
    """Whether a token's turn of this project is queued or running (the Studio refuses then)."""
    return bool(
        await db.scalar(
            select(
                exists().where(BuilderTurn.project_id == project_id, BuilderTurn.status.in_(OPEN))
            )
        )
    )


async def _by_key(db: AsyncSession, token_id: str, idem: str) -> BuilderTurn | None:
    return await db.scalar(
        select(BuilderTurn).where(
            BuilderTurn.token_id == token_id, BuilderTurn.idempotency_key == idem
        )
    )


async def start(
    app: FastAPI,
    db: AsyncSession,
    project: Project,
    text: str,
    token: PersonalToken,
    idem: str | None,
) -> BuilderTurn:
    """Queue a turn of `project` for `token` and start it in the background. The caller has
    checked the token may build this project. Raises `OutsideRefused` (409 busy, 429 too many
    turns this hour)."""
    from zerolag.generate.build import build_running  # import cycle

    now = datetime.now(UTC)
    if idem is not None:
        earlier = await _by_key(db, token.id, idem)
        if earlier is not None:
            if earlier.created_at > now - IDEMPOTENCY_WINDOW:
                return earlier  # a retry gets its turn back
            earlier.idempotency_key = None  # the key is free again after 24 hours
            await db.flush()
    # The project's row lock: two starts of one project can't both pass the busy check.
    await db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    if (
        turn_running(project.id)
        or build_running(project.id)
        or await token_turn_open(db, project.id)
    ):
        await db.rollback()
        raise OutsideRefused(409, BUSY)
    oldest = await db.scalar(
        select(func.min(BuilderTurn.created_at))
        .where(BuilderTurn.token_id == token.id, BuilderTurn.created_at > now - timedelta(hours=1))
        .group_by(BuilderTurn.token_id)
        .having(func.count() >= TURNS_PER_HOUR)
    )
    if oldest is not None:
        await db.rollback()
        retry = max(1, int((oldest + timedelta(hours=1) - now).total_seconds()) + 1)
        raise OutsideRefused(429, TOO_MANY_TURNS, retry)
    await db.refresh(project)
    plan_before = await db.scalar(
        select(func.max(PrdVersion.version)).where(PrdVersion.project_id == project.id)
    )
    turn = BuilderTurn(
        project_id=project.id,
        owner_id=project.owner_id,
        token_id=token.id,
        status="queued",
        input_json=jobs.seal({"text": text}, app.state.settings),
        idempotency_key=idem,
        messages_before=len(project.messages or []),
        plan_before=plan_before,
        created_at=now,
    )
    db.add(turn)
    try:
        await db.commit()
    except IntegrityError:  # the same key, sent twice at once: the other one won
        await db.rollback()
        existing = await _by_key(db, token.id, idem) if idem is not None else None
        if existing is None:
            raise
        return existing
    _spawn(_run(app, turn.id, VIA.format(name=token.name), token.id), turn.id)
    return turn


def _spawn(coro: Any, turn_id: str) -> None:
    """Run `coro` on the running loop in a clean context, kept in `_tasks` until it ends."""
    task = asyncio.get_running_loop().create_task(coro, context=contextvars.Context())
    _tasks[turn_id] = task
    task.add_done_callback(lambda _t: _tasks.pop(turn_id, None))


async def _run(app: FastAPI, turn_id: str, via: str, token_id: str) -> None:
    """The background turn. Never raises (except cancellation)."""
    sm = app.state.sessionmaker
    try:
        async with sm() as db:
            turn = await db.scalar(
                select(BuilderTurn).where(BuilderTurn.id == turn_id).with_for_update()
            )
            if turn is None or turn.status != "queued":
                return
            turn.status = "running"
            turn.started_at = datetime.now(UTC)
            await db.commit()
            text = jobs.unseal(turn.input_json, app.state.settings)["text"]
            project_id = turn.project_id
    except Exception:
        log.exception("could not start builder turn %s", turn_id)
        await _finish(app, turn_id, STOPPED, statuses=OPEN)
        return
    error: str | None = None
    try:
        async with sm() as db:
            project = await db.get(Project, project_id)
            if project is None:
                return  # the project (and so the turn) is gone
            await run_turn(app, db, project, text, via=via, personal_token_id=token_id)
    except TurnError as exc:
        error = str(exc)  # already a plain sentence
    except Exception:
        log.exception("builder turn %s failed", turn_id)
        error = STOPPED
    await _finish(app, turn_id, error)


async def _finish(
    app: FastAPI, turn_id: str, error: str | None, statuses: tuple[str, ...] = ("running",)
) -> None:
    """End the turn `done` (or `failed` with `error`) unless it already ended (a sweep)."""
    try:
        async with app.state.sessionmaker() as db:
            await db.execute(
                update(BuilderTurn)
                .where(BuilderTurn.id == turn_id, BuilderTurn.status.in_(statuses))
                .values(
                    status="failed" if error else "done",
                    error=error,
                    ended_at=datetime.now(UTC),
                )
            )
            await db.commit()
    except Exception:
        log.exception("could not record the end of builder turn %s", turn_id)


async def view(db: AsyncSession, turn: BuilderTurn) -> dict[str, Any]:
    """The turn as the caller sees it. Its messages are the ones after the person's own,
    up to the next person's message (a later turn's)."""
    project = await db.get(Project, turn.project_id)
    after = list((project.messages if project else [])[turn.messages_before + 1 :])
    ours: list[dict[str, Any]] = []
    for m in after:
        if m.get("role") == "user":
            break
        ours.append(m)
    reply = [m["text"] for m in ours if m.get("role") == "assistant" and m.get("text")]
    question = None
    for m in reversed(ours):
        if isinstance(q := m.get("question"), dict):
            question = {
                "text": q.get("text", ""),
                "options": [{"id": o["id"], "label": o["label"]} for o in q.get("options", [])],
                "allow_other": bool(q.get("allowOther")),
            }
            break
    plan_version = None
    if turn.started_at is not None:
        newer = select(func.max(PrdVersion.version)).where(
            PrdVersion.project_id == turn.project_id,
            PrdVersion.version > (turn.plan_before or 0),
        )
        if turn.ended_at is not None:
            newer = newer.where(PrdVersion.created_at <= turn.ended_at)
        plan_version = await db.scalar(newer)
    return {
        "id": turn.id,
        "status": turn.status,
        "reply": reply,
        "question": question,
        "plan_version": plan_version,
        "declined": any(f"\n{DECLINE_HEADING}\n" in t for t in reply),
        "error": turn.error,
    }


async def _fail(app: FastAPI, condition: Any, now: datetime) -> list[str]:
    async with app.state.sessionmaker() as db:
        ids = list(
            (
                await db.scalars(
                    update(BuilderTurn)
                    .where(BuilderTurn.status.in_(OPEN), condition)
                    .values(status="failed", error=STOPPED, ended_at=now)
                    .returning(BuilderTurn.id)
                )
            ).all()
        )
        await db.commit()
    return ids


async def sweep(app: FastAPI, now: datetime) -> None:
    """Every minute: a turn running (or still queued) for over 30 minutes ends `failed`, and
    this process stops it."""
    cutoff = now - STUCK_AFTER
    stuck = or_(
        (BuilderTurn.status == "running") & (BuilderTurn.started_at < cutoff),
        (BuilderTurn.status == "queued") & (BuilderTurn.created_at < cutoff),
    )
    for turn_id in await _fail(app, stuck, now):
        task = _tasks.get(turn_id)
        if task is not None:
            task.cancel()


async def recover(app: FastAPI) -> None:
    """At startup: every turn left queued or running by a restart ends `failed`."""
    running = list(_tasks)
    await _fail(app, BuilderTurn.id.not_in(running) if running else true(), datetime.now(UTC))


async def stop_all() -> None:
    """Cancel this process's turns and wait for them (shutdown); they end at the next start."""
    tasks = list(_tasks.values())
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


jobs.register_tick(TICK, EVERY_MINUTE, sweep)
