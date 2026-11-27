import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import anyio
import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.db import get_session
from zerolag.http import anthropic_error
from zerolag.models_catalog.catalog import ModelInfo
from zerolag.proxy import upstream
from zerolag.proxy.limits import effective_cap, requests_last_minute, spent_today
from zerolag.proxy.metering import Usage, record
from zerolag.proxy.sse import UsageAccumulator
from zerolag.proxy.tokens import ModelToken, authenticate

router = APIRouter(prefix="/proxy/anthropic")

Db = Annotated[AsyncSession, Depends(get_session)]
_PASS_HEADERS = ("content-type", "request-id")
log = logging.getLogger(__name__)


@dataclass
class Checked:
    token: ModelToken
    user: User
    model: ModelInfo
    body: bytes
    parsed: dict


def _plaintext_token(request: Request) -> str | None:
    if key := request.headers.get("x-api-key"):
        return key.strip()
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


async def run_checks(request: Request, db: AsyncSession) -> Checked | Response:
    """Token, body, model, provider key, daily cap, agent rate. Shared with the streaming path."""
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
    if "stream" in parsed and not isinstance(parsed["stream"], bool):
        return anthropic_error(400, "invalid_request_error", "'stream' must be a boolean")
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
    if not settings.anthropic_api_key.get_secret_value():
        return anthropic_error(503, "api_error", "zerolag has no model provider key configured")

    now = datetime.now(UTC)
    user = await db.get(User, token.owner_id)
    cap = effective_cap(user, settings)
    if await spent_today(db, token.owner_id, now) >= cap:
        return anthropic_error(
            429,
            "rate_limit_error",
            f"Daily spend limit of ${cap:.2f} reached. It resets at 00:00 UTC.",
            headers={"x-should-retry": "false"},
        )

    if (
        token.agent_id is not None
        and await requests_last_minute(db, token.agent_id, now) >= settings.agent_rpm_limit
    ):
        return anthropic_error(
            429, "rate_limit_error", "Too many requests for this agent. Try again in a minute."
        )
    return Checked(token=token, user=user, model=model, body=raw, parsed=parsed)


def _usage_of(response: httpx.Response) -> Usage:
    try:
        data = response.json()
    except ValueError:
        return Usage()
    usage = data.get("usage") if isinstance(data, dict) else None
    return Usage.from_anthropic(usage) if isinstance(usage, dict) else Usage()


async def _stream_response(request: Request, checked: Checked, started: float) -> Response:
    try:
        upstream_response = await upstream.open_stream(
            request.app.state.upstream,
            request.app.state.settings,
            checked.body,
            request.headers,
        )
    except httpx.TransportError:
        await _record_fresh(request, checked, Usage(), 502, started, streamed=True)
        return anthropic_error(502, "api_error", "Could not reach the model provider")

    status = upstream_response.status_code
    headers = {k: v for k in _PASS_HEADERS if (v := upstream_response.headers.get(k))}
    if status != 200:
        try:
            await upstream_response.aread()
        except httpx.TransportError:
            await _record_fresh(request, checked, Usage(), 502, started, streamed=True)
            return anthropic_error(502, "api_error", "Could not reach the model provider")
        finally:
            await upstream_response.aclose()
        await _record_fresh(
            request, checked, _usage_of(upstream_response), status, started, streamed=True
        )
        return Response(content=upstream_response.content, status_code=status, headers=headers)

    headers["content-type"] = "text/event-stream"
    acc = UsageAccumulator()

    done = False

    async def finish() -> None:
        """Close upstream and record, exactly once, on every exit path. Never raises."""
        nonlocal done
        if done:
            return
        done = True
        with anyio.CancelScope(shield=True), anyio.move_on_after(10) as scope:
            try:
                await upstream_response.aclose()
            except Exception:  # noqa: BLE001
                log.warning("closing upstream stream failed")
            acc.close()
            await _record_fresh(request, checked, acc.usage, status, started, streamed=True)
        if scope.cancelled_caught:
            log.error("stream cleanup timed out")

    async def body():
        try:
            async for chunk in upstream_response.aiter_raw():
                acc.feed(chunk)
                yield chunk
        finally:
            await finish()

    return _MeteredStream(body(), finish, status_code=status, headers=headers)


class _MeteredStream(StreamingResponse):
    """Owns the body iterator's lifetime: Starlette never closes it when send() is cancelled."""

    def __init__(self, content, finish, **kwargs) -> None:
        super().__init__(content, **kwargs)
        self._finish = finish

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                except Exception:  # noqa: BLE001
                    log.warning("closing stream body failed")
                await self._finish()  # covers a generator that never started


async def _record_fresh(
    request: Request,
    checked: Checked,
    usage: Usage,
    status_code: int,
    started: float,
    *,
    streamed: bool,
) -> None:
    """Record and commit in a new session, before the response is sent. Never raises."""
    try:
        async with request.app.state.sessionmaker() as session:
            await record(
                session,
                token=checked.token,
                model=checked.model,
                usage=usage,
                status_code=status_code,
                latency_ms=int((time.monotonic() - started) * 1000),
                streamed=streamed,
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - never raise out of cleanup
        log.error("failed to record usage event: %s", type(exc).__name__)


@router.post("/v1/messages")
async def messages(request: Request, db: Db) -> Response:
    checked = await run_checks(request, db)
    if isinstance(checked, Response):
        return checked
    # Release the request transaction (and the last_used_at row lock) before calling upstream:
    # same-token calls must not serialise, and recording uses its own pooled connection.
    await db.commit()

    started = time.monotonic()
    if checked.parsed.get("stream") is True:
        return await _stream_response(request, checked, started)

    try:
        upstream_response = await upstream.forward(
            request.app.state.upstream,
            request.app.state.settings,
            checked.body,
            request.headers,
        )
    except httpx.TransportError:
        await _record_fresh(request, checked, Usage(), 502, started, streamed=False)
        return anthropic_error(502, "api_error", "Could not reach the model provider")

    # Committed before the response is returned, so a failed send cannot roll it back.
    await _record_fresh(
        request,
        checked,
        _usage_of(upstream_response),
        upstream_response.status_code,
        started,
        streamed=False,
    )
    headers = {k: v for k in _PASS_HEADERS if (v := upstream_response.headers.get(k))}
    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        headers=headers,
    )
