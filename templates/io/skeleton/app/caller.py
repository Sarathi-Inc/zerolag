"""Who is calling: the optional `X-User-Id` header, kept for the length of the request.

The agent doesn't authenticate users; the app that holds the agent's API key vouches for
them. Runs, conversations (and memory) are kept apart per user id.
"""

import json
from contextvars import ContextVar

from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import PUBLIC_PATHS

MAX_USER_ID_CHARS = 200
INVALID_USER = f"X-User-Id must be 1 to {MAX_USER_ID_CHARS} characters, with no control characters."

_user: ContextVar[str | None] = ContextVar("zl_user", default=None)


def current_user() -> str | None:
    """The caller's user id for this request, or None when none was sent."""
    return _user.get()


def valid_user_id(value: str) -> bool:
    return 0 < len(value) <= MAX_USER_ID_CHARS and all(
        ord(c) >= 32 and ord(c) != 127 for c in value
    )


class CallerMiddleware:
    """Reads `X-User-Id` (400 when it isn't valid); public paths are left alone."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        user: str | None = None
        for name, value in scope["headers"]:
            if name == b"x-user-id":
                try:
                    user = value.decode("utf-8")
                except UnicodeDecodeError:
                    user = ""
                if not valid_user_id(user):
                    await _reject(send)
                    return
                break
        token = _user.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            _user.reset(token)


async def _reject(send: Send) -> None:
    body = json.dumps({"detail": INVALID_USER}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 400,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})
