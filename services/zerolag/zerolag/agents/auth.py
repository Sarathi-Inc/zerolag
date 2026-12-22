"""Bearer auth for every surface (REST, MCP, A2A) except the public paths.

Ported from the skeleton's app/auth.py; the key is checked by `key_check` (the router knows
the deployed agent's key hash, or the preview's key) instead of being compared to an env value.
"""

import json
from collections.abc import Callable

from starlette.types import ASGIApp, Receive, Scope, Send

PUBLIC_PATHS = frozenset({"/health", "/.well-known/agent-card.json"})
PREFIX = b"Bearer "


class BearerAuth:
    """Rejects HTTP requests without `Authorization: Bearer <agent key>` with a 401, and
    refuses every other connection type (websockets) except the app's lifespan."""

    def __init__(self, app: ASGIApp, key_check: Callable[[str], bool]) -> None:
        self.app = app
        self._key_check = key_check

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["path"] in PUBLIC_PATHS or self._allowed(scope):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"detail": "Send your agent API key as 'Authorization: Bearer <key>'."})
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body.encode()})

    def _allowed(self, scope: Scope) -> bool:
        for name, value in scope["headers"]:
            if name == b"authorization":
                if not value.startswith(PREFIX) or len(value) == len(PREFIX):
                    return False
                try:
                    key = value[len(PREFIX) :].decode("ascii")
                except UnicodeDecodeError:
                    return False
                return bool(self._key_check(key))
        return False
