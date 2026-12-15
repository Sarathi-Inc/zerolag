"""POST /knowledge/search: a deployed agent asks its checklist's documents for passages.

Authenticated with the agent's `zlm_` token, like /tools. The scope is the agent's own
checklist (never the token owner's whole library). Passages are returned as data; the
agent's own model writes the answer. Each call is recorded as a free ToolEvent that is
committed before the response goes out, so Activity can show knowledge use."""

import logging
import time
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.db import get_session
from zerolag.knowledge import tool as knowledge_tool
from zerolag.knowledge.retrieval import retrieve_passages
from zerolag.knowledge.scope import scope_for_agent
from zerolag.proxy.limits import KNOWLEDGE_MINUTE_LIMIT, knowledge_calls_last_minute
from zerolag.proxy.routes import _plaintext_token
from zerolag.proxy.tokens import authenticate
from zerolag.tools.models import ToolEvent
from zerolag.tools.routes import TOO_LARGE, UNAUTHORISED
from zerolag_knowledge.scope import Scope

log = logging.getLogger(__name__)
router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]

TOOL = "knowledge"
MAX_BODY = 8 * 1024
NOTE = knowledge_tool.NOTE
NEEDS_AGENT = "Knowledge needs an agent token."
TOO_FAST = "This agent is searching its knowledge too often — slow down."
BAD_REQUEST = (
    "Send a JSON object with a query of 1 to 2000 characters and an optional k from 1 to 12."
)
FAILED = "Knowledge search didn't work."


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=8, ge=1, le=12, strict=True)


def _refuse(status: int, sentence: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": sentence})


@router.post("/knowledge/search")
async def knowledge_search(request: Request, db: Db) -> JSONResponse:
    plaintext = _plaintext_token(request)
    token = await authenticate(db, plaintext) if plaintext else None
    if token is None:
        return _refuse(401, UNAUTHORISED)
    if token.agent_id is None or token.purpose not in ("agent", "preview"):
        return _refuse(403, NEEDS_AGENT)
    if not token.may_use_tool(knowledge_tool.NAME):
        return _refuse(403, knowledge_tool.NOT_BUILT_FOR)
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > MAX_BODY:
        return _refuse(413, TOO_LARGE)
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _refuse(413, TOO_LARGE)
    try:
        body = SearchBody.model_validate_json(raw)
    except ValidationError:
        return _refuse(422, BAD_REQUEST)

    # Count and admit under a per-token lock; the event is committed with the check.
    await db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtext(f"knowledge:{token.owner_id}:{token.agent_id}")
            )
        )
    )
    recent = await knowledge_calls_last_minute(
        db, token.owner_id, token.agent_id, outside=token.outside
    )
    if recent >= KNOWLEDGE_MINUTE_LIMIT:
        db.add(_event(token, status="refused"))
        await db.commit()
        return _refuse(429, TOO_FAST)
    event = _event(token, status="ok")
    db.add(event)
    await db.flush()
    event_id = event.id
    owner_id = token.owner_id
    project_id = await knowledge_tool.project_id_for(db, owner_id, token.agent_id)
    await db.commit()

    started = time.monotonic()
    status, result = "ok", None
    try:
        agent_scope = await scope_for_agent(db, project_id) if project_id else Scope.of([])
        passages, refused = await retrieve_passages(
            db, request.app, agent_scope, body.query, owner_id=owner_id, k=body.k
        )
        result = {"passages": passages, "refused": refused, "note": NOTE}
    except Exception as exc:  # noqa: BLE001 - a plain error, never a 500 with internals
        log.error("knowledge search failed: %s", type(exc).__name__)
        status = "error"
    latency_ms = int((time.monotonic() - started) * 1000)
    try:
        async with request.app.state.sessionmaker() as session:
            await session.execute(
                update(ToolEvent)
                .where(ToolEvent.id == event_id)
                .values(status=status, latency_ms=latency_ms)
            )
            await session.commit()  # before the response
    except Exception as exc:  # noqa: BLE001
        log.error("failed to record knowledge event: %s", type(exc).__name__)
    if result is None:
        return _refuse(500, FAILED)
    return JSONResponse(result)


def _event(token, *, status: str) -> ToolEvent:
    return ToolEvent(
        owner_id=token.owner_id,
        agent_id=token.agent_id,
        token_id=token.id,
        tool=TOOL,
        status=status,
        cost_usd=Decimal(0),
        latency_ms=0,
    )
