"""/api/employees/{project_id}/can-ask: the owner's list of agents an AI employee may ask.

Session only; another owner's employee, or one only shared in, is "not found". Writes are
committed before the response is sent.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.handoffs import members
from zerolag.handoffs.members import CanAskError, Member
from zerolag.http import require_json

router = APIRouter(
    prefix="/api/employees/{project_id}/can-ask",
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
async def put_can_ask(project_id: str, body: CanAskBody, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        listed = await members.set_can_ask(db, owner.id, project_id, body.member_ids)
    except CanAskError as e:
        raise _refuse(e) from None
    return {"members": [_member(m) for m in listed]}


@router.get("/options")
async def get_options(project_id: str, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        found = await members.options_for(db, owner.id, project_id)
    except CanAskError as e:
        raise _refuse(e) from None
    return {"members": [_member(m) for m in found]}
