"""An Anthropic SDK client that calls Zerolag's own gateway in-process.

Every builder model call goes through the metered gateway with a short-lived `builder`
token, so the builder's spend is recorded and capped like any other call. The token is
revoked when the turn ends, and the gateway refuses it after `BUILDER_TOKEN_TTL` anyway.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import anthropic
import httpx2
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.proxy.limits import LIMIT_HEADER
from zerolag.proxy.tokens import ModelToken, issue_token

BASE_URL = "http://zerolag.internal/gateway"
TOKEN_NAME = "Builder session"


@asynccontextmanager
async def builder_client(
    app: FastAPI,
    db: AsyncSession,
    owner_id: str,
    *,
    long_running: bool = False,
    agent_id: str | None = None,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
) -> AsyncIterator[anthropic.AsyncAnthropic]:
    """`db` is the caller's session; it is not used for the token. The token is issued and
    revoked in short sessions of their own, committed at once, because the gateway
    authenticates it on another connection while the caller's transaction is still open.
    `long_running`: the build of a `task` agent (its token lives as long as that build).
    `agent_id` and `actor_user_id`: a collaborator's turn on that agent (its spend counts
    toward the agent's helper allowance). `personal_token_id`: the personal token whose turn
    or build this is (its spend counts on that token)."""
    del db
    async with app.state.sessionmaker() as s:
        plaintext, row = await issue_token(
            s,
            owner_id,
            "builder",
            TOKEN_NAME,
            long_running=long_running,
            agent_id=agent_id,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        )
        token_id = row.id
        await s.commit()
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=BASE_URL
        ) as http:
            yield anthropic.AsyncAnthropic(
                base_url=BASE_URL, api_key=plaintext, http_client=http, max_retries=0
            )
    finally:
        # Shielded: a cancelled turn must still revoke its token.
        await asyncio.shield(_revoke(app, token_id))


def helper_refusal(exc: anthropic.APIStatusError) -> str | None:
    """The helper allowance's sentence when that is what refused the call (it is the
    collaborator's own limit, shown as it is), else None."""
    if exc.response.headers.get(LIMIT_HEADER) != "helper_limit":
        return None
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    sentence = error.get("message") if isinstance(error, dict) else None
    return sentence if isinstance(sentence, str) else None


async def _revoke(app: FastAPI, token_id: str) -> None:
    async with app.state.sessionmaker() as s:
        token = await s.get(ModelToken, token_id)
        if token is not None and token.revoked_at is None:
            token.revoked_at = datetime.now(UTC)
        await s.commit()
