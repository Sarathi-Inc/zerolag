"""The Studio's browser API: browser jobs (list, detail with the live view, take over, resume,
stop) and saved logins.

Session only: a model token never resumes or stops a run, and never sees the live view. The
live view URL is in a run's detail only while the run is active, for the embedded frame.
Errors are plain sentences; writes are committed before the response.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.identity import KIND as ASSISTANT_KIND
from zerolag.assistant.identity import SHOWN_NAME
from zerolag.browser import runs
from zerolag.browser.loop import check_open
from zerolag.browser.models import BrowserProfile, BrowserRun
from zerolag.browser.provider import BrowserError
from zerolag.builder.models import Project
from zerolag.connections import approvals, crypto
from zerolag.connections.crypto import ConnectionsError
from zerolag.connections.models import StandingPermission
from zerolag.http import require_json
from zerolag.proxy.limits import studio_sentence
from zerolag.tools.public_fetch import system_resolver

MSG_SESSION_ONLY = "Only you can manage browser jobs."
MSG_NOT_FOUND = "That browser job wasn't found."
MSG_NO_PROFILE = "That website login wasn't found."
MSG_NAME_TAKEN = "You already have a saved login with that name."
MSG_NOT_WAITING = "This browser job isn't waiting for you."
MSG_NOT_RUNNING = "This browser job isn't running."
DEV_TOKEN = "Developer token"
DELETED_AGENT = "Deleted agent"
LIST_LIMIT = 50


async def session_only(request: Request) -> None:
    auth = request.headers.get("authorization", "").strip().lower()
    if request.headers.get("x-api-key") is not None or auth.startswith("bearer zlm_"):
        raise HTTPException(status_code=403, detail=MSG_SESSION_ONLY)


router = APIRouter(
    prefix="/api/browser",
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class LoginIn(BaseModel):
    start_url: str = Field(min_length=1, max_length=2000)


async def _agent_names(db: Any, owner_id: str, rows: list[BrowserRun]) -> dict[str, str]:
    ids = {r.agent_id for r in rows if r.agent_id}
    if not ids:
        return {}
    found = await db.execute(
        select(Project.id, Project.title, Project.kind).where(
            Project.owner_id == owner_id, Project.id.in_(ids)
        )
    )
    # the Assistant's own runs show as Delegate, its name in everything people see
    return {
        pid: SHOWN_NAME if kind == ASSISTANT_KIND else title for pid, title, kind in found.all()
    }


def _summary(r: BrowserRun, names: dict[str, str], settings: Any) -> dict[str, Any]:
    if r.agent_id is None:
        agent = DEV_TOKEN
    else:
        agent = names.get(r.agent_id) or DELETED_AGENT
    return {
        "id": r.id,
        "goal": r.goal,
        "agent": agent,
        "status": r.status,
        "needs": runs.needs(r.status),
        "message": runs.message(r.status)
        if r.status in ("needs_you", "waiting_approval")
        else None,
        # a spending refusal is stored public (agents read it too); the Studio adds the contact
        "error": studio_sentence(r.error, settings)
        if r.error and r.status in ("error", "stopped")
        else None,
        "steps": r.steps,
        "minutes": round(r.minutes or 0.0, 1),
        "created_at": r.created_at,
        "ended_at": r.ended_at,
    }


async def _detail(request: Request, db: Any, owner: User, r: BrowserRun) -> dict[str, Any]:
    names = await _agent_names(db, owner.id, [r])
    out = _summary(r, names, request.app.state.settings)
    out["approval_id"] = r.approval_id if r.status == "waiting_approval" else None
    out["live_view_url"] = runs.live_view(request.app, r)
    out["result"] = (
        runs.decrypt_result(r, request.app.state.settings) if r.status == "done" else None
    )
    return out


async def _owned(db: Any, owner: User, run_id: str) -> BrowserRun:
    r = await db.scalar(
        select(BrowserRun).where(BrowserRun.id == run_id, BrowserRun.owner_id == owner.id)
    )
    if r is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_FOUND)
    return r


@router.get("")
async def browser_info(request: Request, owner: Owner) -> dict[str, bool]:
    """Whether browser use is set up here (Studio hides its pages when it isn't)."""
    return {"enabled": runs.enabled(request.app)}


@router.get("/runs")
async def list_runs(request: Request, db: Db, owner: Owner) -> list[dict[str, Any]]:
    rows = list(
        (
            await db.scalars(
                select(BrowserRun)
                .where(BrowserRun.owner_id == owner.id)
                .order_by(BrowserRun.created_at.desc())
                .limit(LIST_LIMIT)
            )
        ).all()
    )
    names = await _agent_names(db, owner.id, rows)
    return [_summary(r, names, request.app.state.settings) for r in rows]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    return await _detail(request, db, owner, await _owned(db, owner, run_id))


@router.post("/runs/{run_id}/takeover")
async def take_over(run_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    r = await _owned(db, owner, run_id)
    if not await runs.take_over(request.app, r):
        raise HTTPException(status_code=409, detail=MSG_NOT_RUNNING)
    await db.commit()
    return await _detail(request, db, owner, r)


@router.post("/runs/{run_id}/resume")
async def resume(run_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    r = await _owned(db, owner, run_id)
    if runs.is_login(request.app, r):  # "I'm done" on a login session saves it
        return await stop(run_id, request, db, owner)
    if not await runs.resume(request.app, r):
        raise HTTPException(status_code=409, detail=MSG_NOT_WAITING)
    await db.commit()
    return await _detail(request, db, owner, r)


@router.post("/runs/{run_id}/stop")
async def stop(run_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    r = await _owned(db, owner, run_id)
    if r.status not in runs.ACTIVE:
        raise HTTPException(status_code=409, detail=MSG_NOT_RUNNING)
    live = runs.handles(request.app).get(r.id)
    orphan_session = r.session_id if live is None else None
    runs.request_stop(request.app, r)
    await runs.expire_approval(db, r.approval_id, owner_id=owner.id)
    await db.commit()
    await runs.close_session(request.app, orphan_session)
    return await _detail(request, db, owner, r)


# --- saved logins ----------------------------------------------------------------------------


def _profile(p: BrowserProfile) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "created_at": p.created_at,
        "last_used_at": p.last_used_at,
    }


@router.get("/profiles")
async def list_profiles(db: Db, owner: Owner) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(BrowserProfile)
        .where(BrowserProfile.owner_id == owner.id)
        .order_by(BrowserProfile.created_at.desc())
    )
    return [_profile(p) for p in rows.all()]


@router.post("/profiles", status_code=201)
async def create_profile(body: ProfileIn, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    if not runs.enabled(request.app):
        raise HTTPException(status_code=409, detail=runs.NOT_SET_UP)
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(status_code=422, detail="Give the saved login a name.")
    taken = await db.scalar(
        select(BrowserProfile.id).where(
            BrowserProfile.owner_id == owner.id, BrowserProfile.name == name
        )
    )
    if taken is not None:
        raise HTTPException(status_code=409, detail=MSG_NAME_TAKEN)
    try:
        context_id = await request.app.state.browser_provider.create_context(owner.id)
    except BrowserError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    try:
        cipher = crypto.encrypt(context_id, request.app.state.settings)
    except ConnectionsError as exc:
        raise HTTPException(status_code=409, detail=runs.NOT_SET_UP) from exc
    p = BrowserProfile(owner_id=owner.id, name=name, context_ciphertext=cipher)
    db.add(p)
    await db.flush()
    out = _profile(p)
    await db.commit()
    return out


@router.post("/profiles/{profile_id}/login")
async def login(
    profile_id: str, body: LoginIn, request: Request, db: Db, owner: Owner
) -> dict[str, Any]:
    """The saved login's browser in live view, on `start_url`, for the person to log in. No
    model acts. Stopping the job (Save login) ends it and keeps the login."""
    found = await db.scalar(
        select(BrowserProfile.id).where(
            BrowserProfile.id == profile_id, BrowserProfile.owner_id == owner.id
        )
    )
    if found is None:
        raise HTTPException(status_code=404, detail=MSG_NO_PROFILE)
    if not runs.enabled(request.app):
        raise HTTPException(status_code=409, detail=runs.NOT_SET_UP)
    start_url = body.start_url.strip()
    resolver = request.app.state.tools_resolver or system_resolver
    if refused := await check_open(start_url, resolver):
        raise HTTPException(status_code=422, detail=refused)
    run_id, error = await runs.start_login(request.app, owner.id, profile_id, start_url)
    if error is not None:
        status = 409 if error == runs.TOO_MANY else 404 if error == runs.NO_PROFILE else 502
        raise HTTPException(status_code=status, detail=error)
    assert run_id is not None
    return await _detail(request, db, owner, await _owned(db, owner, run_id))


@router.delete("/profiles/{profile_id}", status_code=204)
async def delete_profile(profile_id: str, request: Request, db: Db, owner: Owner) -> Response:
    p = await db.scalar(
        select(BrowserProfile).where(
            BrowserProfile.id == profile_id, BrowserProfile.owner_id == owner.id
        )
    )
    if p is None:
        raise HTTPException(status_code=404, detail=MSG_NO_PROFILE)
    provider = getattr(request.app.state, "browser_provider", None)
    if provider is not None:
        try:
            await provider.delete_context(
                crypto.decrypt(p.context_ciphertext, request.app.state.settings)
            )
        except (BrowserError, ConnectionsError):
            pass  # the saved login goes from Zerolag either way
    # Agents allowed this saved login lose the permission with it.
    await db.execute(
        delete(StandingPermission).where(
            StandingPermission.owner_id == owner.id,
            StandingPermission.app == approvals.BROWSER_APP,
            StandingPermission.action == runs.login_permission(p.id),
        )
    )
    await db.delete(p)
    await db.commit()
    return Response(status_code=204)
