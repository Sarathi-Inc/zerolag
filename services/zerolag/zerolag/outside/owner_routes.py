"""/api/employees/{project_id}/outside: the owner switches outside access on, makes and revokes
keys, and rotates the webhook secret. Session only; another owner's employee is "not found".
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.routes import session_only
from zerolag.assistant.runtime import unseal
from zerolag.http import require_json
from zerolag.outside import keys
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import EmployeeKey, EmployeeTask, PersonalToken

router = APIRouter(
    prefix="/api/employees/{project_id}/outside",
    tags=["outside"],
    dependencies=[Depends(session_only), Depends(require_json)],
)
Owner = Annotated[User, Depends(current_user)]
KeyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
RECENT_TASKS = 10


class KeyBody(BaseModel):
    name: KeyName


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _key(k: EmployeeKey) -> dict[str, Any]:
    return {
        "id": k.id,
        "name": k.name,
        "created_at": _iso(k.created_at),
        "last_used_at": _iso(k.last_used_at),
    }


def _refuse(e: OutsideRefused) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.sentence)


async def _state(request: Request, db: Db, owner: User, project_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    employee = await keys.owned_employee(db, owner.id, project_id)
    rows = await db.scalars(
        select(EmployeeKey)
        .where(EmployeeKey.employee_id == employee.id, EmployeeKey.revoked_at.is_(None))
        .order_by(EmployeeKey.created_at, EmployeeKey.id)
    )
    tasks = await db.execute(
        select(EmployeeTask, func.coalesce(EmployeeKey.name, PersonalToken.name))
        .outerjoin(EmployeeKey, EmployeeKey.id == EmployeeTask.key_id)
        .outerjoin(PersonalToken, PersonalToken.id == EmployeeTask.token_id)
        .where(EmployeeTask.employee_id == employee.id)
        .order_by(EmployeeTask.created_at.desc(), EmployeeTask.id)
        .limit(RECENT_TASKS)
    )
    recent = []
    for t, key_name in tasks.all():
        body = unseal(t.input_json, settings) or {}
        text = body.get("input") if isinstance(body, dict) else ""
        recent.append(
            {
                "id": t.id,
                "status": t.status,
                "thread_id": t.thread_id,
                "created_at": _iso(t.created_at),
                "title": " ".join(str(text or "").split()[:6]),
                "key_name": key_name,  # the key's or token's, kept after it is revoked
            }
        )
    base = settings.public_base_url.rstrip("/")
    return {
        "enabled": employee.outside_enabled,
        "slug": employee.slug,
        "base_url": f"{base}/employees/{employee.slug}" if employee.slug else None,
        "keys": [_key(k) for k in rows],
        "has_webhook_secret": employee.webhook_secret is not None,
        "recent_tasks": recent,
    }


@router.get("")
async def get_outside(project_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        return await _state(request, db, owner, project_id)
    except OutsideRefused as e:
        raise _refuse(e) from None


@router.post("/enable")
async def enable(project_id: str, request: Request, db: Db, owner: Owner) -> dict[str, Any]:
    settings = request.app.state.settings
    try:
        before = await keys.owned_employee(db, owner.id, project_id)
        first = before.webhook_secret is None
        employee = await keys.enable(db, owner.id, project_id, settings)
        out = await _state(request, db, owner, project_id)
    except OutsideRefused as e:
        raise _refuse(e) from None
    if first:
        out["webhook_secret"] = unseal(employee.webhook_secret, settings)
    return out


@router.post("/disable")
async def disable(project_id: str, request: Request, db: Db, owner: Owner) -> dict[str, bool]:
    try:
        await keys.disable(db, owner.id, project_id, request.app.state.settings)
    except OutsideRefused as e:
        raise _refuse(e) from None
    return {"enabled": False}


@router.post("/keys", status_code=201)
async def create_key(project_id: str, body: KeyBody, db: Db, owner: Owner) -> dict[str, Any]:
    try:
        key, plaintext = await keys.create_key(db, owner.id, project_id, body.name)
    except OutsideRefused as e:
        raise _refuse(e) from None
    return {"key": _key(key), "plaintext": plaintext}


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(project_id: str, key_id: str, request: Request, db: Db, owner: Owner) -> None:
    try:
        await keys.revoke_key(db, owner.id, project_id, key_id, request.app.state.settings)
    except OutsideRefused as e:
        raise _refuse(e) from None


@router.post("/webhook-secret")
async def webhook_secret(project_id: str, request: Request, db: Db, owner: Owner) -> dict[str, str]:
    try:
        secret = await keys.rotate_webhook_secret(
            db, owner.id, project_id, request.app.state.settings
        )
    except OutsideRefused as e:
        raise _refuse(e) from None
    return {"webhook_secret": secret}
