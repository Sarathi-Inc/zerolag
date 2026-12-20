import json
import time
from datetime import UTC, datetime
from typing import Annotated

import anyio
import httpx
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.db import get_session
from zerolag.http import anthropic_error
from zerolag.models_catalog.routing import effective_route, resolve_model_name
from zerolag.proxy import upstream
from zerolag.proxy.limits import LIMIT_HEADER, requests_last_minute, spend_refusal
from zerolag.proxy.metered import (
    UNREACHABLE,
    UPSTREAM_BOUND_S,
    Checked,
    MeteredStream,
    may_have_reached_provider,
    record_fresh,
    record_upstream_failure,
    run_to_completion,
    stream_finisher,
    with_cost,
)
from zerolag.proxy.metering import Usage
from zerolag.proxy.openai_compat.gateway import handle_openai
from zerolag.proxy.openai_compat.request import BadRequest, UnsupportedFeature, to_openai_request
from zerolag.proxy.sse import UsageAccumulator
from zerolag.proxy.tokens import AGENT_PURPOSES, authenticate

# Mounted by app.py at GATEWAY_PREFIX (documented) and at LEGACY_PREFIX (alias, hidden).
# The path names the API *format* callers speak (Anthropic Messages); the provider is
# chosen by the request's `model`, not by the path.
GATEWAY_PREFIX = "/gateway"
LEGACY_PREFIX = "/proxy/anthropic"
router = APIRouter()

Db = Annotated[AsyncSession, Depends(get_session)]
_PASS_HEADERS = ("content-type", "request-id")


def _plaintext_token(request: Request) -> str | None:
    if key := request.headers.get("x-api-key"):
        return key.strip()
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def _bad_request(message: str) -> Response:
    return anthropic_error(400, "invalid_request_error", message)


async def run_checks(request: Request, db: AsyncSession) -> Checked | Response:
    """Token, body, model, route, request shape, daily cap, agent rate. Shared by every path."""
    settings = request.app.state.settings
    catalog = request.app.state.catalog
    plaintext = _plaintext_token(request)
    token = await authenticate(db, plaintext) if plaintext else None
    if token is None:
        return anthropic_error(401, "authentication_error", "Invalid Zerolag model token")

    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("model"), str):
        return _bad_request("Body must be a JSON object with a string 'model'")
    if "stream" in parsed and not isinstance(parsed["stream"], bool):
        return _bad_request("'stream' must be a boolean")
    name = parsed["model"]

    model = resolve_model_name(catalog, name)
    if model is None:
        return _bad_request(f"Model '{name}' is not available on Zerolag")
    if not model.enabled:
        return _bad_request(f"Model '{name}' is restricted on Zerolag")
    route = effective_route(
        catalog, model, request.app.state.provider_keys, request.app.state.base_urls
    )
    if route is None:
        return anthropic_error(
            503,
            "api_error",
            f"Zerolag has no key configured for provider '{model.provider}'",
            headers={"x-should-retry": "false"},
        )
    max_tokens = parsed.get("max_tokens")
    if (
        isinstance(max_tokens, int)
        and not isinstance(max_tokens, bool)
        and max_tokens > model.max_output
    ):
        return _bad_request(f"max_tokens exceeds this model's limit of {model.max_output}")
    if route.provider.wire == "openai":
        try:
            to_openai_request(parsed, model, route)  # dry run: refuse before any upstream call
        except UnsupportedFeature as exc:
            return _bad_request(f"'{exc.feature}' is not supported for model '{model.id}'")
        except BadRequest as exc:
            return _bad_request(exc.message)
        except Exception:  # noqa: BLE001 - a malformed body is the caller's error, never a 500
            return _bad_request("Malformed request body")

    now = datetime.now(UTC)
    user = await db.get(User, token.owner_id)
    refusal = await spend_refusal(db, token, user, settings, now)
    if refusal is not None:
        return anthropic_error(
            429,
            "rate_limit_error",
            refusal.sentence,
            headers={"x-should-retry": "false", LIMIT_HEADER: refusal.code},
        )

    # long_running is per token, the count per person and agent: an agent's tokens must share
    # the flag.
    if (
        token.purpose in AGENT_PURPOSES
        and token.agent_id is not None
        and await requests_last_minute(
            db, token.agent_id, now, outside=token.outside, owner_id=token.owner_id
        )
        >= (settings.task_rpm_limit if token.long_running else settings.agent_rpm_limit)
    ):
        return anthropic_error(
            429, "rate_limit_error", "Too many requests for this agent. Try again in a minute."
        )
    return Checked(token=token, user=user, model=model, route=route, body=raw, parsed=parsed)


def _anthropic_body(checked: Checked) -> bytes:
    """The caller's bytes; `model` is rewritten only when the caller sent a catalog id."""
    if checked.parsed["model"] == checked.model.id:
        return json.dumps({**checked.parsed, "model": checked.route.api_model}).encode()
    return checked.body


def _usage_of(response: httpx.Response) -> Usage:
    try:
        data = response.json()
    except ValueError:
        return Usage()
    usage = data.get("usage") if isinstance(data, dict) else None
    return Usage.from_anthropic(usage) if isinstance(usage, dict) else Usage()


def _pass_headers(response: httpx.Response) -> dict[str, str]:
    return {k: v for k in _PASS_HEADERS if (v := response.headers.get(k))}


async def _stream_response(request: Request, checked: Checked, started: float) -> Response:
    try:
        upstream_response = await upstream.open_stream(
            request.app.state.upstream, checked.route, _anthropic_body(checked), request.headers
        )
    except httpx.HTTPError:
        await record_fresh(request, checked, Usage(), 502, started, streamed=True)
        return anthropic_error(502, "api_error", UNREACHABLE)

    status = upstream_response.status_code
    headers = _pass_headers(upstream_response)
    if status != 200:
        try:
            await upstream_response.aread()
        except httpx.HTTPError:
            await record_fresh(request, checked, Usage(), 502, started, streamed=True)
            return anthropic_error(502, "api_error", UNREACHABLE)
        finally:
            await upstream_response.aclose()
        await record_fresh(
            request, checked, _usage_of(upstream_response), status, started, streamed=True
        )
        return Response(content=upstream_response.content, status_code=status, headers=headers)

    headers["content-type"] = "text/event-stream"
    acc = UsageAccumulator()

    async def record_usage() -> None:
        acc.close()
        await record_fresh(request, checked, acc.usage, status, started, streamed=True)

    finish = stream_finisher(upstream_response.aclose, record_usage)

    async def body():
        try:
            async for chunk in upstream_response.aiter_raw():
                acc.feed(chunk)
                yield chunk
        finally:
            await finish()

    return MeteredStream(body(), finish, status_code=status, headers=headers)


async def _forward_and_record(request: Request, checked: Checked, started: float) -> Response:
    upstream_response, failure = None, None
    with anyio.move_on_after(UPSTREAM_BOUND_S) as bound:
        try:
            upstream_response = await upstream.forward(
                request.app.state.upstream,
                checked.route,
                _anthropic_body(checked),
                request.headers,
            )
        except httpx.HTTPError as exc:
            failure = exc
    if bound.cancelled_caught or upstream_response is None:
        # After the request may have reached the provider (which may bill), record an estimate.
        billable = failure is None or may_have_reached_provider(failure)
        await record_upstream_failure(request, checked, started, streamed=False, billable=billable)
        return anthropic_error(502, "api_error", UNREACHABLE)

    # Committed before the response is returned, so a failed send cannot roll it back.
    cost = await record_fresh(
        request,
        checked,
        _usage_of(upstream_response),
        upstream_response.status_code,
        started,
        streamed=False,
    )
    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        headers=with_cost(
            _pass_headers(upstream_response), cost if upstream_response.status_code == 200 else None
        ),
    )


@router.post("/v1/messages")
async def messages(request: Request, db: Db) -> Response:
    checked = await run_checks(request, db)
    if isinstance(checked, Response):
        return checked
    # Release the request transaction (and the last_used_at row lock) before calling upstream:
    # same-token calls must not serialise, and recording uses its own pooled connection.
    await db.commit()

    started = time.monotonic()
    if checked.route.provider.wire == "openai":
        return await handle_openai(request, checked, started)
    if checked.parsed.get("stream") is True:
        return await _stream_response(request, checked, started)
    # Shielded: a cancelled request can't skip recording a call the provider may bill.
    return await run_to_completion(lambda: _forward_and_record(request, checked, started))
