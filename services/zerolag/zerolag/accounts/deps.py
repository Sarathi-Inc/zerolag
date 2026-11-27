from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts import service
from zerolag.accounts.models import User
from zerolag.db import get_session

COOKIE = "zl_session"

Db = Annotated[AsyncSession, Depends(get_session)]


async def current_user(request: Request, db: Db) -> User:
    token = request.cookies.get(COOKIE)
    user = await service.user_for_token(db, token) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="Not logged in")
    return user
