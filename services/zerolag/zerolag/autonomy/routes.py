"""/api/projects/{id}/autonomy: an agent's self-improvement setting, its standing, its open
release watch, and its Hidden and Core tests. /api/notices: what the owner should hear about.
/api/self-improvement: the account's switch that pauses every agent's self-improvement.

The agent's owner only (a collaborator gets 403, another person's project is a 404); the
notices and the switch are the signed-in person's own, session only. Every write is
committed before the response is sent.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import func, select, update

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.autonomy import notices, pools
from zerolag.autonomy.models import AgentRun, Notice, ReleaseWatch
from zerolag.autonomy.shadow import CANARY_JOBS, SHADOW_JOBS
from zerolag.autonomy.store import AUTOMATIC_CLEAN_RELEASES, ensure_row
from zerolag.builder.models import Project
from zerolag.builder.routes import CurrentUser, Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.http import require_json
from zerolag.improve import gate
from zerolag.improve.anchors import MIN_ANCHORS, load_anchors
from zerolag.scoped import OwnerScope
from zerolag.sharing.access import AgentAccess, OwnerAgent
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store

router = APIRouter(prefix="/api/projects", tags=["autonomy"])

NOT_AVAILABLE = "Long-running agents don't improve themselves yet."


async def _project(access: AgentAccess) -> tuple[Project, dict[str, Any]]:
    project = access.project
    return project, await saved.plan_data(access.scope.db, project.id)


def _available(plan: dict[str, Any]) -> bool:
    return plan.get("template") in saved.SAVED_TEMPLATES


@router.post("/{project_id}/autonomy/prepare", status_code=202)
async def prepare(
    _user: CurrentUser, _json: Json, access: OwnerAgent, request: Request
) -> dict[str, str]:
    """Write the agent's missing Hidden and Core tests in the background."""
    db = access.scope.db
    project, plan = await _project(access)
    if plan.get("template") == "task":
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not _available(plan) or await versions_store.current_version(db, project.id) is None:
        raise HTTPException(status_code=409, detail=pools.NO_PLAN)
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=await runs.busy_detail(db, project.id))
    try:
        row = await ensure_row(db, project.id, project.owner_id)
        row.pools_status, row.pools_error = "generating", None
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    pools.start(request.app, project.id, project.owner_id)
    return {"poolsStatus": "generating"}


# ---- the setting and standing

NEEDED = {
    "cleanReleases": AUTOMATIC_CLEAN_RELEASES,
    "anchors": MIN_ANCHORS,
    "core": gate.READY_CORE,
    "hidden": gate.READY_HIDDEN,
}


class AutonomyBody(BaseModel):
    """`mode` sets the setting; `resume` true turns self-improvement back on after it was
    paused by two rollbacks."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["earned", "suggest", "off"] | None = None
    resume: bool = False

    @model_validator(mode="after")
    def _something(self) -> "AutonomyBody":
        if self.mode is None and not self.resume:
            raise ValueError("Choose a setting.")
        return self


def _iso(dt: datetime) -> str:
    return (
        (dt if dt.tzinfo else dt.replace(tzinfo=UTC))
        .astimezone(UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )


async def _watch_view(db: Any, project_id: str) -> dict[str, Any] | None:
    """The agent's open release watch, as Studio shows it."""
    from zerolag.autonomy.watch import WINDOW_RUNS

    w = await db.scalar(
        select(ReleaseWatch)
        .where(ReleaseWatch.project_id == project_id, ReleaseWatch.stage != "closed")
        .order_by(ReleaseWatch.started_at.desc())
        .limit(1)
    )
    if w is None:
        return None
    runs_seen = await db.scalar(
        select(func.count())
        .select_from(AgentRun)
        .where(
            AgentRun.project_id == project_id,
            AgentRun.version_number == w.version_number,
            AgentRun.created_at >= w.started_at,
        )
    )
    state = w.state or {}
    return {
        "version": w.version_number,
        "previous": w.previous_number,
        "kind": w.kind,
        "stage": w.stage,
        "runs": min(runs_seen or 0, WINDOW_RUNS),
        "runsNeeded": WINDOW_RUNS,
        "startedAt": _iso(w.started_at),
        "shadow": {"done": len(state.get("shadow") or []), "of": SHADOW_JOBS},
        "canary": {"done": len(state.get("canary") or []), "of": CANARY_JOBS},
    }


async def _view(
    request: Request, scope: OwnerScope, project: Project, plan: dict[str, Any]
) -> dict[str, Any]:
    """The setting as Studio shows it; creates the row on first read and ends a generation no
    run here still owns. The caller commits."""
    db, settings = scope.db, request.app.state.settings
    row = await ensure_row(db, project.id, project.owner_id)
    if row.pools_status == "generating" and not runs.busy(project.id):
        row.pools_status, row.pools_error = "failed", pools.INTERRUPTED
    rows = await saved.list_rows(db, project.id)
    try:
        core = [
            {"id": r.id, "input": pools.input_line(saved.open_case(r, settings))}
            for r in rows
            if r.pool == "core"
        ]
    except ConnectionsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    anchors = len(await load_anchors(db, settings, project.id)) if _available(plan) else 0
    return {
        "mode": row.mode,
        "standing": row.standing,
        "cleanReleases": row.clean_releases,
        "needed": dict(NEEDED),
        "have": {
            "anchors": anchors,
            "core": len(core),
            "hidden": sum(1 for r in rows if r.pool == "hidden"),
        },
        "poolsStatus": row.pools_status,
        "poolsError": row.pools_error,
        "coreTests": core,
        "available": _available(plan),
        "pausedAfterRollbacks": row.paused_after_rollbacks,
        "watch": await _watch_view(db, project.id),
        # automatic improvements started today (UTC), for the budget line
        "automaticToday": row.auto_started if row.auto_day == datetime.now(UTC).date() else 0,
    }


@router.get("/{project_id}/autonomy")
async def get_autonomy(access: OwnerAgent, request: Request) -> dict[str, Any]:
    scope = access.scope
    project, plan = await _project(access)
    view = await _view(request, scope, project, plan)
    await scope.db.commit()
    return view


@router.put("/{project_id}/autonomy")
async def put_autonomy(
    _user: CurrentUser, _json: Json, access: OwnerAgent, body: AutonomyBody, request: Request
) -> dict[str, Any]:
    """Set the mode (`set_autonomy`)."""
    return await set_autonomy(request, access, body)


def check_settable(plan: dict[str, Any]) -> None:
    """Refuses a mode for an agent that can't improve itself (409, a sentence)."""
    if plan.get("template") == "task":
        raise HTTPException(status_code=409, detail=NOT_AVAILABLE)
    if not _available(plan):
        raise HTTPException(status_code=409, detail=pools.NO_PLAN)


async def set_autonomy(request: Request, access: AgentAccess, body: AutonomyBody) -> dict:
    """Set the mode, as the Studio does (it commits). Choosing Earned or Suggest while the
    agent has never had its tests written starts writing them (when its run slot is free;
    otherwise the next trigger does). Standing is never set here. `/v1` calls it too."""
    scope = access.scope
    db = scope.db
    project, plan = await _project(access)
    if body.mode is None:  # only turning it back on after rollbacks (AI employees too)
        row = await ensure_row(db, project.id, project.owner_id)
        if body.resume:
            row.paused_after_rollbacks = False
        view = await _view(request, scope, project, plan)
        await db.commit()
        return view
    check_settable(plan)
    row = await ensure_row(db, project.id, project.owner_id)
    row.mode = body.mode
    if body.resume:
        row.paused_after_rollbacks = False
    start = (
        body.mode != "off"
        and row.pools_status == "none"
        and await versions_store.current_version(db, project.id) is not None
        and runs.reserve(project.id)
    )
    try:
        if start:
            row.pools_status, row.pools_error = "generating", None
        view = await _view(request, scope, project, plan)
        await db.commit()
    except BaseException:
        if start:
            runs.release(project.id)
        raise
    if start:
        pools.start(request.app, project.id, project.owner_id)
    return view


# ---- notices and the account's switch

account_router = APIRouter(
    prefix="/api",
    tags=["notices"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]
NOTICES_SHOWN = 50


def notice_view(n: Notice) -> dict[str, Any]:
    return {
        "id": n.id,
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "projectId": n.project_id,
        "createdAt": _iso(n.created_at),
        "readAt": _iso(n.read_at) if n.read_at else None,
    }


@account_router.get("/notices")
async def list_notices(db: Db, owner: Owner, unread: bool = False) -> dict[str, Any]:
    where = [Notice.owner_id == owner.id]
    if unread:
        where.append(Notice.read_at.is_(None))
    rows = await db.scalars(
        select(Notice)
        .where(*where)
        .order_by(Notice.created_at.desc(), Notice.id.desc())
        .limit(NOTICES_SHOWN)
    )
    return {"notices": [notice_view(n) for n in rows]}


@account_router.post("/notices/read-all")
async def read_all(db: Db, owner: Owner) -> dict[str, Any]:
    await db.execute(
        update(Notice)
        .where(Notice.owner_id == owner.id, Notice.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    await db.commit()
    return {"ok": True}


@account_router.post("/notices/{notice_id}/read")
async def read_one(notice_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    if not await notices.mark_read(db, owner.id, notice_id, datetime.now(UTC)):
        raise HTTPException(status_code=404, detail="That notice wasn't found.")
    await db.commit()
    return {"ok": True}


class PauseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


def _switch(request: Request, owner: User) -> dict[str, bool]:
    return {
        "paused": bool(owner.self_improvement_paused),
        "emailReady": notices.email_ready(request.app.state.settings),
    }


@account_router.get("/self-improvement")
async def get_switch(request: Request, owner: Owner) -> dict[str, bool]:
    return _switch(request, owner)


@account_router.put("/self-improvement")
async def put_switch(body: PauseBody, request: Request, db: Db, owner: Owner) -> dict[str, bool]:
    """Pause or resume every agent's self-improvement. Watching and rolling back keep
    running."""
    owner.self_improvement_paused = body.paused
    await db.commit()
    return _switch(request, owner)
