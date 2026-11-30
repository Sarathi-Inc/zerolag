"""`GET /v1/tasks/{id}/events`: the task's events as Server-Sent Events, read from
`task_events` (spec §6.6).

Each event is `id: {seq}`, `event: {type}`, `data: {json}`. `Last-Event-ID` resumes after
that seq. A `: keep-alive` comment goes out after `keepalive_s` (15 s) without events. The
stream ends after the task's final `status` event (key `status:end`; the status column is
set a moment earlier, so it isn't what ends the stream), and also when the agent stops
(the client reconnects with `Last-Event-ID`), and once a poll finds nothing new from a
task that had already ended at the poll before (its final event was never written: a stop
between the status and the event). `marker` events (the unknown-outcome guard's
bookkeeping) are never sent.
"""

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from . import messages
from .taskstore import TERMINAL

KEEPALIVE_S = 15.0
POLL_S = 0.5
PAGE = 500
HIDDEN = frozenset({"marker"})

router = APIRouter()


@router.get("/v1/tasks/{task_id}/events")
async def task_events(request: Request, task_id: str) -> StreamingResponse:
    state = request.app.state
    store, durable = state.store, state.durable
    if await store.get(task_id) is None:
        raise HTTPException(404, messages.TASK_NOT_FOUND)
    raw = request.headers.get("last-event-id", "").strip()
    try:
        after = int(raw) if raw else 0
    except ValueError:
        raise HTTPException(400, messages.BAD_EVENT_ID) from None
    keepalive = getattr(state, "keepalive_s", KEEPALIVE_S)
    poll = getattr(state, "poll_s", POLL_S)

    async def stream() -> AsyncIterator[str]:
        seq = after
        loop = asyncio.get_running_loop()
        last_sent = loop.time()
        ended_before = False  # the task had ended before the last poll
        while not durable.draining:
            task = await store.get(task_id)
            ended = task is None or task.status in TERMINAL
            events = await store.events_after(task_id, seq, PAGE)
            for e in events:
                seq = e.seq
                if e.type in HIDDEN:
                    continue
                data = json.dumps(e.data, ensure_ascii=False, separators=(",", ":"))
                yield f"id: {e.seq}\nevent: {e.type}\ndata: {data}\n\n"
                last_sent = loop.time()
                if e.type == "status" and e.key == "status:end":
                    return
            if len(events) == PAGE:
                continue
            if not events and ended_before:
                return  # ended a poll ago, and still no final event: it was never written
            ended_before = ended
            if loop.time() - last_sent >= keepalive:
                yield ": keep-alive\n\n"
                last_sent = loop.time()
            await asyncio.sleep(poll)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
