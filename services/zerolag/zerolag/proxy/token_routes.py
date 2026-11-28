from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from zerolag.http import require_json
from zerolag.proxy import tokens
from zerolag.proxy.tokens import ModelToken
from zerolag.scoped import OwnerScope, owner_scope

router = APIRouter(prefix="/api/model-tokens")

Scope = Annotated[OwnerScope, Depends(owner_scope)]

MAX_ACTIVE = 10


class NewToken(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.get("")
async def list_tokens(scope: Scope) -> list[dict]:
    # Only tokens the person made. Builder, preview and agent tokens are Zerolag's own.
    rows = await scope.list(
        ModelToken, ModelToken.purpose == "dev", order_by=ModelToken.created_at.desc()
    )
    return [
        {
            "id": t.id,
            "name": t.name,
            "purpose": t.purpose,
            "prefix": t.prefix,
            "created_at": t.created_at,
            "last_used_at": t.last_used_at,
            "revoked_at": t.revoked_at,
        }
        for t in rows
    ]


@router.post("", status_code=201)
async def create_token(
    scope: Scope, _json: Annotated[None, Depends(require_json)], body: NewToken
) -> dict:
    active = await scope.db.scalar(
        select(func.count())
        .select_from(ModelToken)
        .where(
            ModelToken.owner_id == scope.owner_id,
            ModelToken.purpose == "dev",
            ModelToken.revoked_at.is_(None),
        )
    )
    if (active or 0) >= MAX_ACTIVE:
        raise HTTPException(status_code=409, detail="You have 10 tokens — revoke one first.")
    plaintext, row = await tokens.issue_token(scope.db, scope.owner_id, "dev", body.name)
    return {"id": row.id, "name": row.name, "prefix": row.prefix, "token": plaintext}


@router.delete("/{id}", status_code=204)
async def revoke_token(id: str, scope: Scope) -> Response:
    row = await scope.get(ModelToken, id)
    if row.purpose != "dev":
        raise HTTPException(status_code=404, detail="Not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
    return Response(status_code=204)
