import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.db import get_session
from zerolag.http import anthropic_error
from zerolag.models_catalog.catalog import ModelInfo
from zerolag.proxy import upstream
from zerolag.proxy.limits import effective_cap, requests_last_minute, spent_today
from zerolag.proxy.metering import Usage, record
from zerolag.proxy.tokens import ModelToken, authenticate

router = APIRouter(prefix="/proxy/anthropic")

Db = Annotated[AsyncSession, Depends(get_session)]
_PASS_HEADERS = ("content-type", "request-id")


@dataclass
class Checked:
    token: ModelToken
    user: User
    model: ModelInfo
    body: bytes


def _plaintext_token(request: Request) -> str | None:
    if key := request.headers.get("x-api-key"):
        return key.strip()
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


async def run_checks(request: Request, db: AsyncSession) -> Checked | Response:
    """Checks 1-5: token, body, model, daily cap, agent rate. Shared with the streaming path."""
    settings = request.app.state.settings
    plaintext = _plaintext_token(request)
    token = await authenticate(db, plaintext) if plaintext else None
    if token is None:
        return anthropic_error(401, "authentication_error", "Invalid zerolag model token")

    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("model"), str):
        return anthropic_error(
            400, "invalid_request_error", "Body must be a JSON object with a string 'model'"
        )
    name = parsed["model"]

    model = request.app.state.catalog.by_api_model("anthropic", name)
    if model is None:
        return anthropic_error(
            400, "invalid_request_error", f"Model '{name}' is not available on zerolag"
        )
    if not model.enabled:
        return anthropic_error(
            400, "invalid_request_error", f"Model '{name}' is restricted on zerolag"
        )

    now = datetime.now(UTC)
    user = await db.get(User, token.owner_id)
    cap = effective_cap(user, settings)
    if await spent_today(db, token.owner_id, now) >= cap:
        return anthropic_error(
            429,
            "rate_limit_error",
            f"Daily spend limit of ${cap:.2f} reached. It resets at 00:00 UTC.",
        )

    if (
        token.agent_id is not None
        and await requests_last_minute(db, token.agent_id, now) >= settings.agent_rpm_limit
    ):
        return anthropic_error(
            429, "rate_limit_error", "Too many requests for this agent. Try again in a minute."
        )
    return Checked(token=token, user=user, model=model, body=raw)


def _usage_of(response: httpx.Response) -> Usage:
    try:
        data = response.json()
    except ValueError:
        return Usage()
    usage = data.get("usage") if isinstance(data, dict) else None
    return Usage.from_anthropic(usage) if isinstance(usage, dict) else Usage()


@router.post("/v1/messages")
async def messages(request: Request, db: Db) -> Response:
    checked = await run_checks(request, db)
    if isinstance(checked, Response):
        return checked

    started = time.monotonic()
    try:
        upstream_response = await upstream.forward(
            request.app.state.upstream,
            request.app.state.settings,
            checked.body,
            request.headers,
        )
    except httpx.TransportError:
        await record(
            db,
            token=checked.token,
            model=checked.model,
            usage=Usage(),
            status_code=502,
            latency_ms=int((time.monotonic() - started) * 1000),
            streamed=False,
        )
        return anthropic_error(502, "api_error", "Could not reach the model provider")

    await record(
        db,
        token=checked.token,
        model=checked.model,
        usage=_usage_of(upstream_response),
        status_code=upstream_response.status_code,
        latency_ms=int((time.monotonic() - started) * 1000),
        streamed=False,
    )
    headers = {k: v for k in _PASS_HEADERS if (v := upstream_response.headers.get(k))}
    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        headers=headers,
    )
