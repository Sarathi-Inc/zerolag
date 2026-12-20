"""/api/employees/{project_id}/can-ask: the owner's list of agents an AI employee may ask;
/api/handoffs/trace/{job_id}: the hand-offs of a task.

Session only; another owner's employee, or one only shared in, is "not found". Writes are
committed before the response is sent.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.assistant.routes import session_only, still_reaches
from zerolag.autonomy import pools
from zerolag.handoffs import members, trace
from zerolag.handoffs.members import CanAskError, Member
from zerolag.http import require_json

router = APIRouter(
    prefix="/api/employees/{project_id}/can-ask",
    tags=["handoffs"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
trace_router = APIRouter(
    prefix="/api/handoffs",
    tags=["handoffs"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]


class CanAskBody(BaseModel):
    member_ids: list[str]


def _member(m: Member) -> dict[str, Any]:
    return {
        "project_id": m.project_id,
        "name": m.name,
        "kind": m.kind,
        "job": m.job,
        "ready": m.ready,
    }


def _refuse(e: CanAskError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.sentence)


@router.get("")
async def get_can_ask(project_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        await members.owned_employee_project(db, owner.id, project_id)
    except CanAskError as e:
        raise _refuse(e) from None
    return {"members": [_member(m) for m in await members.members_for(db, owner.id, project_id)]}


@router.put("")
async def put_can_ask(
    project_id: str, body: CanAskBody, request: Request, db: Db, owner: Owner
) -> dict[str, Any]:
    try:
        await members.owned_employee_project(db, owner.id, project_id)
        before = {m.project_id for m in await members.members_for(db, owner.id, project_id)}
        listed = await members.set_can_ask(db, owner.id, project_id, body.member_ids)
    except CanAskError as e:
        raise _refuse(e) from None
    out = {"members": [_member(m) for m in listed]}
    await db.commit()
    if {m.project_id for m in listed} != before:
        # A lead with someone (new) to ask gets one Core test of a wrong member answer.
        pools.top_up_handoff_case(request.app, project_id, owner.id)
    return out


@router.get("/options")
async def get_options(project_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        found = await members.options_for(db, owner.id, project_id)
    except CanAskError as e:
        raise _refuse(e) from None
    return {"members": [_member(m) for m in found]}


@trace_router.get("/trace/{job_id}")
async def get_trace(job_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    """The task's root and every hand-off under it; any job of the chain may be given. A
    task on someone else's AI employee shows only while the person still reaches it."""
    root = await trace.root_of(db, owner.id, job_id)
    if root is None:
        raise HTTPException(status_code=404, detail=trace.NOT_FOUND)
    thread = await db.get(AssistantThread, root.thread_id)
    if thread is not None:
        await still_reaches(db, owner, thread)
    found = await trace.trace(db, owner.id, job_id, settings=request.app.state.settings)
    if found is None:
        raise HTTPException(status_code=404, detail=trace.NOT_FOUND)
    return found
