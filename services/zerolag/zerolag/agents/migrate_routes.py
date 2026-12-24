"""The platform admin's routes for moving agents inside Zerolag and tidying afterwards."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from zerolag.accounts.deps import require_admin
from zerolag.accounts.models import User
from zerolag.agents import migrate
from zerolag.agents.models import AgentMove, AgentMoveRun
from zerolag.builder.models import Project
from zerolag.http import require_json
from zerolag.runtime.target import RuntimeUnavailable

# Same guards as the other admin routes: the CSRF guard first, then admins only.
router = APIRouter(
    prefix="/api/admin/agent-moves",
    dependencies=[Depends(require_json), Depends(require_admin)],
)

Admin = Annotated[User, Depends(require_admin)]

NOT_PENDING = "That agent has nothing to move."
MOVE_FIRST = "Move every agent first, then tidy."


class MoveIn(BaseModel):
    projectId: str | None = None


class TidyIn(BaseModel):
    partial: bool = False


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _run_json(run: AgentMoveRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "kind": run.kind,
        "status": run.status,
        "startedAt": _iso(run.started_at),
        "finishedAt": _iso(run.finished_at),
        "counts": run.counts,
    }


async def _report(s: Any, run: AgentMoveRun | None) -> tuple[dict[str, Any] | None, list[Any]]:
    if run is None:
        return None, []
    rows = (
        await s.execute(
            select(AgentMove, Project.title)
            .join(Project, Project.id == AgentMove.project_id)
            .where(AgentMove.run_id == run.id)
            .order_by(AgentMove.started_at)
        )
    ).all()
    return _run_json(run), _rows_json(rows)


def _rows_json(rows: Any) -> list[dict[str, Any]]:
    return [
        {
            "projectId": m.project_id,
            "name": title or "",
            "group": m.group,
            "outcome": m.outcome,
            "reason": m.reason,
            "counts": m.counts,
            "finishedAt": _iso(m.finished_at),
        }
        for m, title in rows
    ]


@router.get("")
async def overview(request: Request, _: Admin) -> dict[str, Any]:
    app = request.app
    items = await migrate.pending(app)
    async with app.state.sessionmaker() as s:
        run = await s.scalar(select(AgentMoveRun).order_by(AgentMoveRun.started_at.desc()))
        run_json, moves = await _report(s, run)
        # The latest move run, with each agent's latest move across every move run, so one
        # agent moved, then another, then Move all all stay visible (after a tidy too).
        last_move = (
            run
            if run is not None and run.kind == "move"
            else await s.scalar(
                select(AgentMoveRun)
                .where(AgentMoveRun.kind == "move")
                .order_by(AgentMoveRun.started_at.desc())
            )
        )
        move = (
            None
            if last_move is None
            else {
                "run": _run_json(last_move),
                "moves": _rows_json(await migrate.latest_moves(s)),
            }
        )
    return {
        "docker": bool(getattr(app.state.target, "reaches_docker", False)),
        "pending": [
            {"projectId": p.project_id, "name": p.name, "slug": p.slug, "group": p.group}
            for p in items
        ],
        "run": run_json,
        "moves": moves,
        "move": move,
    }


@router.post("/move", status_code=202)
async def move(request: Request, user: Admin, body: MoveIn | None = None) -> dict[str, str]:
    try:
        run_id = await migrate.start_move(
            request.app, user.id, body.projectId if body is not None else None
        )
    except migrate.NotPending:
        raise HTTPException(status_code=404, detail=NOT_PENDING) from None
    except (migrate.MoveRunning, migrate.NoDocker, RuntimeUnavailable) as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    return {"runId": run_id}


@router.post("/tidy", status_code=202)
async def tidy(request: Request, user: Admin, body: TidyIn | None = None) -> dict[str, str]:
    app = request.app
    if not (body is not None and body.partial) and any(
        p.group == "container" for p in await migrate.pending(app)
    ):
        raise HTTPException(status_code=409, detail=MOVE_FIRST)
    try:
        run_id = await migrate.start_tidy(app, user.id)
    except (migrate.MoveRunning, migrate.NoDocker) as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    return {"runId": run_id}
