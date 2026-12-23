"""`GET /v1/tasks/{id}/events`: the task's events as Server-Sent Events, read from the task's
event rows (spec §6.6): a port of the task template's `events_api.py`, unchanged.

Each event is `id: {seq}`, `event: {type}`, `data: {json}`. `Last-Event-ID` resumes after
that seq. A `: keep-alive` comment goes out after `keepalive_s` (15 s) without events. The
stream ends as `service.iter_events` says (after the final `status` event, when the API
drains, ...). `marker` events (the unknown-outcome guard's bookkeeping) are never sent.
"""

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from zerolag.agents.task import messages
from zerolag.agents.task.service import iter_events

router = APIRouter()


@router.get("/v1/tasks/{task_id}/events")
async def task_events(request: Request, task_id: str) -> StreamingResponse:
    state = request.app.state.task_agent
    if await state.store.get(task_id) is None:
        raise HTTPException(404, messages.TASK_NOT_FOUND)
    raw = request.headers.get("last-event-id", "").strip()
    try:
        after = int(raw) if raw else 0
    except ValueError:
        raise HTTPException(400, messages.BAD_EVENT_ID) from None

    async def stream() -> AsyncIterator[str]:
        async for e in iter_events(state, task_id, after):
            if e is None:
                yield ": keep-alive\n\n"
                continue
            data = json.dumps(e.data, ensure_ascii=False, separators=(",", ":"))
            yield f"id: {e.seq}\nevent: {e.type}\ndata: {data}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
