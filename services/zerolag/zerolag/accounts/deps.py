from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts import service
from zerolag.accounts.models import User
from zerolag.db import get_session

COOKIE = "zl_session"

# scope="function": the session commits (and closes) when the endpoint returns, before the
# response is sent. FastAPI's default runs a yield dependency's teardown after the response,
# so a client acting on a reply straight away could still see the old state.
Db = Annotated[AsyncSession, Depends(get_session, scope="function")]


async def current_user(request: Request, db: Db) -> User:
    token = request.cookies.get(COOKIE)
    user = await service.user_for_token(db, token) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="Not logged in")
    return user


async def require_admin(request: Request, user: Annotated[User, Depends(current_user)]) -> User:
    from zerolag.accounts.admin import is_admin

    if not is_admin(user, request.app.state.settings):
        raise HTTPException(status_code=403, detail="Only admins can do that.")
    return user
