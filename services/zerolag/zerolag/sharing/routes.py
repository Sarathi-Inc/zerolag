"""/api/projects/{id}/sharing, invite links and collaborators; POST /api/agents/{id}/copy (your
own copy of an agent you can use); POST /api/invites/preview and POST /api/invites/accept (the
token travels in the body, never the URL)."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.http import require_json
from zerolag.sharing import service
from zerolag.sharing.access import Agent, OwnerAgent
from zerolag.sharing.copy import copy_agent
from zerolag.sharing.models import ProjectCollaborator, ProjectInviteLink

router = APIRouter(tags=["sharing"], dependencies=[Depends(require_json)])

CurrentUser = Annotated[User, Depends(current_user)]
OWNER_ONLY = "Only the agent's owner can do that."
INVALID = "This invite link isn't valid."


def _iso(dt: datetime) -> str:
    return dt.isoformat()


@router.post("/api/agents/{project_id}/copy", status_code=201)
async def make_copy(project_id: str, user: CurrentUser, db: Db, request: Request) -> dict:
    """Your own copy of an agent you can use: its id, and what was not copied."""
    project, not_copied = await copy_agent(request.app, db, user, project_id)
    return {"id": project.id, "notCopied": not_copied}


@router.post("/api/projects/{project_id}/invite-links", status_code=201)
async def create_invite_link(access: OwnerAgent) -> dict:
    """Retired: the owner adds colleagues as co-editors instead."""
    raise HTTPException(status_code=409, detail=service.NO_NEW_LINKS)


@router.get("/api/projects/{project_id}/sharing")
async def get_sharing(access: OwnerAgent, db: Db, request: Request) -> dict:
    return await _sharing(db, access.project, request)


class AllowanceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # "7.50", a number, or null/blank for the default; checked by `service.parse_allowance`.
    helperAllowanceUsd: Any = Field(...)


@router.put("/api/projects/{project_id}/sharing/allowance")
async def set_allowance(body: AllowanceBody, access: OwnerAgent, db: Db, request: Request) -> dict:
    try:
        amount = service.parse_allowance(body.helperAllowanceUsd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await service.set_allowance(db, access.project.id, amount)
    await db.commit()
    return await _sharing(db, access.project, request)


async def _sharing(db: Db, project: Project, request: Request) -> dict:
    """The Share dialog's payload: collaborators, open links and the helper allowance."""
    pid = project.id
    rows = (
        await db.execute(
            select(ProjectCollaborator, User.email)
            .join(User, User.id == ProjectCollaborator.user_id)
            .where(ProjectCollaborator.project_id == pid)
            .order_by(ProjectCollaborator.created_at)
        )
    ).all()
    links = (
        await db.scalars(
            select(ProjectInviteLink)
            .where(
                ProjectInviteLink.project_id == pid,
                ProjectInviteLink.used_at.is_(None),
                ProjectInviteLink.revoked_at.is_(None),
                ProjectInviteLink.expires_at > datetime.now(UTC),
            )
            .order_by(ProjectInviteLink.created_at)
        )
    ).all()
    return {
        "collaborators": [
            {"userId": c.user_id, "email": email, "addedAt": _iso(c.created_at)}
            for c, email in rows
        ],
        "links": [
            {"id": link.id, "createdAt": _iso(link.created_at), "expiresAt": _iso(link.expires_at)}
            for link in links
        ],
        **await service.allowance_view(db, pid, project.owner_id, request.app.state.settings),
    }


@router.delete("/api/projects/{project_id}/invite-links/{link_id}", status_code=204)
async def cancel_invite_link(link_id: str, access: OwnerAgent, db: Db) -> Response:
    link = await db.scalar(
        select(ProjectInviteLink).where(
            ProjectInviteLink.id == link_id, ProjectInviteLink.project_id == access.project.id
        )
    )
    if link is None:
        raise HTTPException(status_code=404, detail="Not found")
    if link.revoked_at is None:
        link.revoked_at = datetime.now(UTC)
    return Response(status_code=204)


@router.delete("/api/projects/{project_id}/collaborators/{user_id}", status_code=204)
async def remove_collaborator(user_id: str, access: Agent, db: Db) -> Response:
    if access.role != "owner" and user_id != access.user.id:
        raise HTTPException(status_code=403, detail=OWNER_ONLY)
    row = await db.get(ProjectCollaborator, (access.project.id, user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
    await db.delete(row)
    # Their test conversations with an AI employee stay for the owner; anything still running
    # there stops, and the cards it waits on expire.
    await jobs.stop_helper_jobs(db, access.owner.id, access.project.id, user_id)
    await db.commit()
    return Response(status_code=204)


class InviteToken(BaseModel):
    token: str = Field(min_length=1, max_length=200)


@router.post("/api/invites/preview")
async def look_at_invite(body: InviteToken, user: CurrentUser, db: Db) -> dict:
    link = await service.find_link(db, body.token)
    judged = await service.judge(db, link, user) if link is not None else None
    if judged is None:
        raise HTTPException(status_code=404, detail=INVALID)
    shown = judged.state not in {"cancelled", "used", "expired"}
    owner = await db.get(User, judged.project.owner_id) if shown else None
    return {
        "state": judged.state,
        "message": service.MESSAGES.get(judged.state),
        "agentTitle": judged.project.title if shown else None,
        "ownerEmail": owner.email if owner is not None else None,
        "projectId": judged.project.id if shown else None,
    }


@router.post("/api/invites/accept")
async def accept_invite(body: InviteToken, user: CurrentUser, db: Db) -> dict:
    link = await service.find_link(db, body.token, lock=True)
    judged = await service.accept(db, link, user) if link is not None else None
    if judged is None:
        raise HTTPException(status_code=404, detail=INVALID)
    if judged.state != "ok":
        raise HTTPException(status_code=409, detail=service.MESSAGES[judged.state])
    return {"projectId": judged.project.id}
