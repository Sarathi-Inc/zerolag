"""POST /tools/{name}: agents (and dev tokens) call Zerolag's built-in tools here.

Authenticated with the same `zlm_` model tokens as the model gateway. Every call is checked
in a fixed order, limited, metered against the owner's daily cap together with model spend,
and recorded as a ToolEvent that is committed before the response goes out.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.browser import tools as browser_tools
from zerolag.connections import tools as app_tools
from zerolag.db import get_session
from zerolag.knowledge import tool as knowledge_tool
from zerolag.proxy.limits import (
    KNOWLEDGE_MINUTE_LIMIT,
    knowledge_calls_last_minute,
    spend_refusal,
    tool_calls_in_run,
    tool_calls_last_minute,
)
from zerolag.proxy.metered import run_to_completion
from zerolag.proxy.routes import _plaintext_token
from zerolag.proxy.tokens import ModelToken, authenticate
from zerolag.tools.models import ToolEvent
from zerolag.tools.registry import (
    REGISTRY,
    ToolContext,
    ToolDef,
    ToolInputError,
    ToolResult,
    validate_input,
)

log = logging.getLogger(__name__)
router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]

RUN_HEADER = "x-zerolag-run-id"
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
RUN_LIMIT = 10
MINUTE_LIMIT = 120
MAX_BODY = 64 * 1024
MAX_NAME_SHOWN = 64

UNAUTHORISED = "Invalid Zerolag model token"
BAD_RUN_ID = "X-Zerolag-Run-Id must be 1 to 64 letters, digits, '-' or '_'."
NOT_AN_OBJECT = "The input must be a JSON object."
TOO_LARGE = "That request is too large."


def run_used_up(cap: int) -> str:
    return f"This run has used its {cap} tool calls."


TOO_FAST = "This agent is making too many tool calls — slow down."
TOO_SLOW = "The tool took too long."
CRASHED = "The tool didn't work."
UNREADABLE = "The tool's reply couldn't be read."


def tool_http(**kw: Any) -> httpx.AsyncClient:
    """Clients for the tools' internal calls (SearXNG, Tavily). trust_env=False: an
    HTTP(S)_PROXY from the environment is never honoured. Public pages go through
    ToolContext.public_http (public_fetch's IP-pinned client), not this."""
    return httpx.AsyncClient(trust_env=False, follow_redirects=False, **kw)


def _reply(
    status: int,
    *,
    ok: bool,
    result: dict | None = None,
    error: str | None = None,
    provider: str | None = None,
    cost: Decimal = Decimal(0),
    latency_ms: int = 0,
) -> JSONResponse:
    body: dict[str, Any] = {"ok": ok}
    if result is not None:
        body["result"] = result
    if error is not None:
        body["error"] = error
    if provider is not None:
        body["provider"] = provider
    body["cost_usd"] = float(cost)
    body["latency_ms"] = latency_ms
    return JSONResponse(status_code=status, content=body)


def _refuse(status: int, sentence: str) -> JSONResponse:
    return _reply(status, ok=False, error=sentence)


def _event(token: ModelToken, tool: str, run_id: str | None, **kw: Any) -> ToolEvent:
    return ToolEvent(
        owner_id=token.owner_id,
        agent_id=token.agent_id,
        token_id=token.id,
        tool=tool,
        run_id=run_id,
        **kw,
    )


class _TooLarge(Exception):
    pass


async def _read_body(request: Request) -> bytes:
    """The body, refused past MAX_BODY whether or not Content-Length says so."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > MAX_BODY:
        raise _TooLarge
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise _TooLarge
    return bytes(raw)


async def _input(request: Request) -> dict:
    raw = await _read_body(request)
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise ToolInputError(NOT_AN_OBJECT) from None
    if not isinstance(data, dict):
        raise ToolInputError(NOT_AN_OBJECT)
    return data


KNOWLEDGE_TOO_FAST = "This agent is searching its knowledge too often — slow down."


async def _limit(
    db: AsyncSession, token: ModelToken, run_id: str | None, settings, name: str = ""
) -> str | None:
    """Steps 5-7: the sentence to refuse with, or None.

    Runs while the token's row is locked (authenticate's last_used_at update) and, for an
    agent token, under a per-agent advisory lock: concurrent calls are counted one at a
    time, each seeing the placeholder events of the calls admitted before it.
    """
    if token.purpose == "agent" and token.agent_id is not None:
        key = f"tools:{token.owner_id}:{token.agent_id}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
    if name == knowledge_tool.NAME and token.agent_id is not None:
        # Knowledge searches have their own per-agent budget, shared with /knowledge/search
        # (same lock key), and don't count toward the minute budget below.
        await db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"knowledge:{token.owner_id}:{token.agent_id}")
                )
            )
        )
        if (
            await knowledge_calls_last_minute(db, token.owner_id, token.agent_id)
            >= KNOWLEDGE_MINUTE_LIMIT
        ):
            return KNOWLEDGE_TOO_FAST
    now = datetime.now(UTC)
    run_cap = token.max_tool_calls if token.max_tool_calls is not None else RUN_LIMIT
    if run_id is not None and await tool_calls_in_run(db, token.id, run_id) >= run_cap:
        return run_used_up(run_cap)
    # long_running is per token, the count per agent: an agent's tokens must share the flag.
    minute_cap = settings.task_tool_rpm_limit if token.long_running else MINUTE_LIMIT
    if await tool_calls_last_minute(db, token, now) >= minute_cap:
        return TOO_FAST
    user = await db.get(User, token.owner_id)
    return await spend_refusal(db, token, user, settings, now)


async def _run(tool: ToolDef, data: dict, ctx: ToolContext) -> ToolResult:
    try:
        return await asyncio.wait_for(tool.run(data, ctx), tool.timeout_s)
    except TimeoutError:
        return ToolResult(ok=False, error=TOO_SLOW)
    except Exception as exc:  # noqa: BLE001 - a tool bug is a plain error, never a 500
        # Type only: the text could carry a URL, header or key.
        log.error("tool %s failed: %s", tool.name, type(exc).__name__)
        return ToolResult(ok=False, error=CRASHED)


def _finish_sessionmaker(request: Request):
    return request.app.state.sessionmaker


async def _run_and_record(
    request: Request, event_id: str, tool: ToolDef, data: dict, ctx: ToolContext
) -> JSONResponse:
    started = time.monotonic()
    out = await _run(tool, data, ctx)
    if out.ok:
        try:  # a result JSON can't carry (NaN, lone surrogates) is an error, not a 500
            json.dumps(out.result, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            out = ToolResult(
                ok=False, error=UNREADABLE, provider=out.provider, cost_usd=out.cost_usd
            )
    latency_ms = int((time.monotonic() - started) * 1000)
    cost = Decimal(out.cost_usd or 0)
    try:
        async with _finish_sessionmaker(request)() as session:
            await session.execute(
                update(ToolEvent)
                .where(ToolEvent.id == event_id)
                .values(
                    provider=out.provider,
                    status=out.status or ("ok" if out.ok else "error"),
                    cost_usd=cost,
                    latency_ms=latency_ms,
                )
            )
            await session.commit()  # before the response: a failed send can't lose it
    except Exception as exc:  # noqa: BLE001 - the caller still gets the tool's answer
        # The placeholder stays: the call still counts toward the run and minute limits.
        log.error("failed to record tool event: %s", type(exc).__name__)
    return _reply(
        200,
        ok=out.ok,
        result=out.result if out.ok else None,
        error=None if out.ok else (out.error or CRASHED),
        provider=out.provider,
        cost=cost,
        latency_ms=latency_ms,
    )


@router.post("/tools/{name}")
async def call_tool(name: str, request: Request, db: Db) -> JSONResponse:
    settings = request.app.state.settings
    # 1. token
    plaintext = _plaintext_token(request)
    token = await authenticate(db, plaintext) if plaintext else None
    if token is None:
        return _refuse(401, UNAUTHORISED)
    # 2. tool exists
    tool = REGISTRY.get(name)
    if tool is None:
        return _refuse(404, f"There's no tool called {name[:MAX_NAME_SHOWN]}.")
    # 3. allowed for this token
    if not token.may_use_tool(name):
        if name == knowledge_tool.NAME:
            return _refuse(403, knowledge_tool.NOT_BUILT_FOR)
        return _refuse(403, f"This agent isn't set up to use {name}.")
    # 4. input (the run id header included)
    run_id = request.headers.get(RUN_HEADER)
    if run_id is not None and not _RUN_ID.fullmatch(run_id):
        return _refuse(422, BAD_RUN_ID)
    try:
        data = validate_input(tool, await _input(request))
    except ToolInputError as exc:
        return _refuse(422, str(exc))
    except _TooLarge:
        return _refuse(413, TOO_LARGE)
    # 5-7. per-run, per-minute, daily cap: refusals are recorded, at no cost
    if sentence := await _limit(db, token, run_id, settings, name):
        db.add(_event(token, name, run_id, status="refused", cost_usd=Decimal(0), latency_ms=0))
        await db.commit()
        return _refuse(429, sentence)
    # Admit the call: a placeholder event, committed in the same transaction as the checks
    # (so before the locks are released), makes the next concurrent call count this one.
    # The tool's outcome overwrites it; if that fails, the placeholder still counts.
    placeholder = _event(token, name, run_id, status="ok", cost_usd=Decimal(0), latency_ms=0)
    db.add(placeholder)
    await db.flush()
    event_id = placeholder.id
    # Releasing the transaction (and the token's row lock) before the tool runs means
    # same-token calls don't serialise behind a 20 s fetch.
    await db.commit()

    ctx = ToolContext(
        http=request.app.state.tools_http,
        settings=settings,
        resolver=request.app.state.tools_resolver,
    )
    if name == knowledge_tool.NAME:
        tool = replace(tool, run=knowledge_tool.runner(request, token))
    elif name in app_tools.NAMES:
        tool = replace(tool, run=app_tools.runner(name, request, token))
    elif name in browser_tools.NAMES:
        tool = replace(tool, run=browser_tools.runner(name, request, token))
    # Shielded: a cancelled request can't skip recording a call a provider may bill.
    return await run_to_completion(lambda: _run_and_record(request, event_id, tool, data, ctx))
