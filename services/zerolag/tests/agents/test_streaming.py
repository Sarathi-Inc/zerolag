"""Streaming through the native router (`agents.streaming.StreamingASGITransport`): a task
agent's event stream reaches the caller of `/agents/<slug>/…` as its events happen, keeps
open on keep-alives, and a caller that goes frees the proxy's stream slot and stops the
agent's stream. Finite answers read exactly as through httpx's own ASGI transport. Task
agents' requests never count against the run ceilings."""

# ruff: noqa: F401, F811

import asyncio
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from agents.fakes import AGENT_KEY
from agents.task.conftest import _fresh_dbos_database, running, settings
from agents.task.served import bare_task, proxied
from agents.task.test_api import ids, read_events
from agents.task.test_research import finish, search
from zerolag.agents.streaming import StreamingASGITransport
from zerolag.runtime import activity
from zerolag.runtime import proxy as agent_proxy


async def _until(check, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


# --- through the proxy and the router -------------------------------------------------------


async def test_events_arrive_while_task_runs(running):
    """The first event reaches the caller of `/agents/<slug>/…` before the task ends."""
    replies = [search("a"), {**finish(), "delay": 3.0}]
    async with proxied(running, replies) as s:
        task = await s.create({"input": "q"})
        head, closed = await read_events(s.client, task["id"], count=1, timeout=2.5)
        assert ids(head) == [1] and not closed
        assert (await s.store.get(task["id"])).status == "running"
        rest, closed = await read_events(s.client, task["id"], last_id=1)
        assert closed and rest[-1]["data"]["status"] == "succeeded"


async def test_keepalive_keeps_stream_open(running):
    """Quiet for many keep-alive periods: the stream stays open on the keep-alives alone,
    and the events after them still arrive, then the stream ends."""
    async with proxied(running) as s:
        s.state.keepalive_s, s.state.poll_s = 0.1, 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})

        async def end_later():
            await asyncio.sleep(1.0)
            await s.store.append_event(task.id, "status", {"status": "succeeded"}, key="status:end")

        ending = asyncio.create_task(end_later())
        events, closed = await read_events(s.client, task.id, timeout=5)
        await ending
        assert closed and ids(events) == [1, 2]
        between = events[1 : events.index(next(e for e in events if e.get("id") == 2))]
        assert len([e for e in between if e == {"comment": "keep-alive"}]) >= 3


async def test_disconnect_frees_stream_slot(running):
    """Review Focus 3: a caller that goes mid-stream gives back the proxy's stream slot, and
    the agent's stream (its request on the router) ends with it."""
    async with proxied(running) as s:
        s.state.keepalive_s, s.state.poll_s = 0.1, 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        entry = next(e for k, e in running.state.native_apps.items() if k[0] == s.a.scope.name())
        streams = running.state.proxy_streams
        async with s.client.stream("GET", f"/v1/tasks/{task.id}/events") as r:
            assert r.status_code == 200
            chunks = r.aiter_raw()
            assert b"id: 1" in await anext(chunks)
            assert streams.get(s.slug) == 1 and entry.in_flight == 1
            assert b"keep-alive" in await anext(chunks)
            assert streams.get(s.slug) == 1  # held while the caller reads
        await _until(lambda: s.slug not in streams and entry.in_flight == 0)
        assert running.state.proxy_in_flight.get(s.slug) is None
        # The slot is really free: a new stream opens and reads.
        head, _ = await read_events(s.client, task.id, count=1)
        assert ids(head) == [1]


async def test_disconnect_frees_the_slot_at_the_cap(running, monkeypatch):
    """With the stream budget full, a caller that goes lets the next one in."""
    monkeypatch.setattr(agent_proxy, "MAX_STREAMS", 1)
    async with proxied(running) as s:
        s.state.keepalive_s, s.state.poll_s = 0.1, 0.05
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        async with s.client.stream("GET", f"/v1/tasks/{task.id}/events") as r:
            chunks = r.aiter_raw()  # held: a dropped iterator closes the connection
            assert b"id: 1" in await anext(chunks)
            busy = await s.client.get(f"/v1/tasks/{task.id}/events")
            assert busy.status_code == 429
            assert b"keep-alive" in await anext(chunks)  # the first stream is still open
        await _until(lambda: s.slug not in running.state.proxy_streams)
        head, _ = await read_events(s.client, task.id, count=1)
        assert ids(head) == [1]


async def test_finite_task_answers_through_the_proxy(running):
    """Plain JSON answers of a task agent read whole through the router (plan 1's chat and
    io tests cover theirs)."""
    async with proxied(running) as s:
        task = await bare_task(s.store)
        got = await s.get(task.id)
        assert got["id"] == task.id and got["status"] == "queued"
        r = await s.client.get("/v1/tasks/tsk_nope")
        assert r.status_code == 404


async def test_task_requests_are_not_counted(running, settings):
    """With no run slots at all, a task agent still takes tasks over REST and MCP (its tasks
    count in the task admission); a chat agent's runs would be refused (test_router)."""
    running.state.settings = running.state.settings.model_copy(
        update={"agent_runs_max": 0, "agent_runs_per_owner_max": 0}
    )
    async with proxied(running) as s:
        await s.create({"input": "q"})
        r = await s.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r.status_code != 429, r.text
        assert running.state.native_runs.total == 0


async def test_activity_reads_native_task_events(running):
    """Activity's event reader reaches a native task agent through the router."""
    async with proxied(running) as s:
        task = await bare_task(s.store)
        await s.store.append_event(task.id, "status", {"status": "running"})
        await s.store.append_event(task.id, "status", {"status": "succeeded"}, key="status:end")
        src = activity._Source("deployed", s.a.scope.name(), AGENT_KEY)
        events, _ = await activity._read_events(running, src, task.id)
        assert [e["data"]["status"] for e in events] == ["running", "succeeded"]


# --- the transport itself -------------------------------------------------------------------


def _client(asgi) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=StreamingASGITransport(asgi), base_url="http://t")


def _old(asgi) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi), base_url="http://t")


async def test_finite_responses_unchanged():
    """JSON, echoed bodies, HEAD, query strings and background work read exactly as httpx's
    own transport reads them; the body ends only once the app's background work is done."""
    after: list[str] = []

    async def echo(request: Request) -> JSONResponse:
        body = await request.body()

        async def later() -> None:
            await asyncio.sleep(0.05)
            after.append("done")

        return JSONResponse(
            {"body": body.decode(), "q": request.url.query, "path": request.url.path},
            status_code=201,
            headers={"x-agent": "1"},
            background=BackgroundTask(later),
        )

    asgi = Starlette(routes=[Route("/e/{x}", echo, methods=["GET", "POST", "HEAD"])])
    for make in (_old, _client):
        after.clear()
        async with make(asgi) as c:

            async def chunks():
                yield b"he"
                yield b"llo"

            r = await c.post("/e/1?a=b", content=chunks())
            assert after == ["done"]
            assert (r.status_code, r.headers["x-agent"]) == (201, "1")
            assert r.json() == {"body": "hello", "q": "a=b", "path": "/e/1"}
            h = await c.head("/e/2")
            assert h.status_code == 201 and h.content == b""


async def test_errors_before_and_after_the_answer():
    async def before(scope, receive, send):
        raise RuntimeError("boom")

    async def after(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"part", "more_body": True})
        raise RuntimeError("boom")

    async def silent(scope, receive, send):
        return

    async with _client(before) as c:
        with pytest.raises(RuntimeError):
            await c.get("/")
    async with _client(after) as c, c.stream("GET", "/") as r:
        got = b""
        with pytest.raises(httpx.ReadError):
            async for chunk in r.aiter_raw():
                got += chunk
        assert got == b"part"
    async with _client(silent) as c:
        with pytest.raises(httpx.RemoteProtocolError):
            await c.get("/")


async def test_answer_returns_before_the_body_ends_and_close_cancels():
    release = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async with _client(slow) as c:
        async with asyncio.timeout(2):
            async with c.stream("GET", "/") as r:
                assert await anext(r.aiter_raw()) == b"first"
        assert cancelled.is_set()


async def test_read_timeout_between_parts():
    async def stalls(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await asyncio.sleep(10)

    async with _client(stalls) as c:
        with pytest.raises(httpx.ReadTimeout):
            await c.get("/", timeout=httpx.Timeout(5.0, read=0.1))


async def test_cancelled_caller_cancels_the_app():
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def hangs(scope, receive, send):
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async with _client(hangs) as c:
        call = asyncio.create_task(c.get("/"))
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert cancelled.is_set()


async def test_streaming_response_disconnect_ends_the_generator():
    """A Starlette stream (as the events API's) stops when the caller closes."""
    closed = asyncio.Event()

    async def ticks():
        try:
            while True:
                yield b": keep-alive\n\n"
                await asyncio.sleep(0.01)
        finally:
            closed.set()

    async def events(request: Request) -> StreamingResponse:
        return StreamingResponse(ticks(), media_type="text/event-stream")

    asgi = Starlette(routes=[Route("/", events)])
    async with _client(asgi) as c:
        async with c.stream("GET", "/") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            assert b"keep-alive" in await anext(r.aiter_raw())
        await asyncio.wait_for(closed.wait(), 2)
