from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from zerolag.http import require_json
from zerolag.proxy import tokens
from zerolag.proxy.tokens import ModelToken
from zerolag.scoped import OwnerScope, owner_scope

router = APIRouter(prefix="/api/model-tokens")

Scope = Annotated[OwnerScope, Depends(owner_scope)]


class NewToken(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@router.get("")
async def list_tokens(scope: Scope) -> list[dict]:
    rows = await scope.list(ModelToken, order_by=ModelToken.created_at.desc())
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
    plaintext, row = await tokens.issue_token(scope.db, scope.owner_id, "dev", body.name)
    return {"id": row.id, "name": row.name, "prefix": row.prefix, "token": plaintext}


@router.delete("/{id}", status_code=204)
async def revoke_token(id: str, scope: Scope) -> Response:
    row = await scope.get(ModelToken, id)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
    return Response(status_code=204)
