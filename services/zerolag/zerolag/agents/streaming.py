"""`StreamingASGITransport`: an httpx transport into an ASGI app (the native router) that
streams. httpx's own `ASGITransport` collects the whole body and waits for the app to end
before it answers, so an event stream (a task's progress) reached nothing until the task was
over. This one runs the app in a task of its own and answers as soon as the app sends
`http.response.start`; the body is read as the app sends it.

- Finite responses read as before: the body ends when the app has sent its last part and
  the app has returned (anything it does after its answer, a background task, runs first).
- Closing the response early (the client went away mid-stream) tells the app the client
  disconnected and cancels its task, so whatever it holds (a proxy's stream slot, a run
  slot, an open agent app) is given back.
- The app's own exception before it answers is raised as is (as httpx's transport does);
  after it answered, the body stops with `httpx.ReadError`, as a dropped connection would.
  An app that ends without answering is an `httpx.RemoteProtocolError`.
- The request's `read` timeout bounds each wait for the next body part
  (`httpx.ReadTimeout`); waiting for the answer itself is left to the caller.
- Cancelling the caller while it waits for the answer cancels the app.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from starlette.types import ASGIApp

__all__ = ["StreamingASGITransport"]

log = logging.getLogger(__name__)

_QUEUE_MAX = 16  # body parts held for a reader that is behind; the app waits past this
_END = object()  # the app's last body part was sent


class StreamingASGITransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        app: ASGIApp,
        root_path: str = "",
        client: tuple[str, int] = ("127.0.0.1", 123),
    ) -> None:
        self.app = app
        self.root_path = root_path
        self.client = client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert isinstance(request.stream, httpx.AsyncByteStream)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(k.lower(), v) for (k, v) in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": self.client,
            "root_path": self.root_path,
        }
        body_chunks = request.stream.__aiter__()
        request_complete = False
        finished = asyncio.Event()  # response complete or client gone: receive -> disconnect
        started: asyncio.Future[tuple[int, list]] = asyncio.get_running_loop().create_future()
        parts: asyncio.Queue[Any] = asyncio.Queue(_QUEUE_MAX)
        head = request.method == "HEAD"
        complete = False

        async def receive() -> dict[str, Any]:
            nonlocal request_complete
            if request_complete:
                await finished.wait()
                return {"type": "http.disconnect"}
            try:
                body = await body_chunks.__anext__()
            except StopAsyncIteration:
                request_complete = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.request", "body": body, "more_body": True}

        async def send(message: Any) -> None:
            nonlocal complete
            if message["type"] == "http.response.start":
                if started.done():
                    raise RuntimeError("The response has already started.")
                started.set_result((message["status"], list(message.get("headers", []))))
            elif message["type"] == "http.response.body":
                if not started.done() or complete:
                    raise RuntimeError("A body part came outside the response.")
                if finished.is_set():  # the client has gone: nobody reads this
                    raise OSError("The client disconnected.")
                body = message.get("body", b"")
                if body and not head:
                    await parts.put(bytes(body))
                if not message.get("more_body", False):
                    complete = True
                    finished.set()
                    await parts.put(_END)

        async def run() -> None:
            try:
                await self.app(scope, receive, send)
            except asyncio.CancelledError:
                started.cancel()  # no-op once answered
                raise
            except BaseException as e:
                if not started.done():
                    started.set_exception(e)
                raise
            if not started.done():
                started.set_exception(
                    httpx.RemoteProtocolError("The agent ended without answering.")
                )

        task = asyncio.create_task(run(), name="native-asgi-request")
        try:
            status, headers = await asyncio.shield(started)
        except BaseException:
            # The caller was cancelled, or the app failed before answering.
            await _stop(task, finished)
            if started.done() and not started.cancelled():
                started.exception()  # retrieved: never logged as unhandled
            current = asyncio.current_task()
            if started.cancelled() and current is not None and not current.cancelling():
                # The app's task was cancelled from elsewhere; the caller wasn't.
                raise httpx.RemoteProtocolError("The agent ended without answering.") from None
            raise
        timeout = request.extensions.get("timeout", {}).get("read")
        stream = _Body(task, parts, finished, timeout)
        return httpx.Response(status, headers=headers, stream=stream, extensions={})


class _Body(httpx.AsyncByteStream):
    def __init__(
        self,
        task: asyncio.Task,
        parts: asyncio.Queue[Any],
        finished: asyncio.Event,
        timeout: float | None,
    ) -> None:
        self._task, self._parts, self._finished, self._timeout = task, parts, finished, timeout
        self._ended = False  # the app sent its last part

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while not self._ended:
            got = asyncio.ensure_future(self._parts.get())
            try:
                done, _ = await asyncio.wait(
                    {got, self._task}, timeout=self._timeout, return_when=asyncio.FIRST_COMPLETED
                )
            except BaseException:
                got.cancel()
                raise
            if got in done:
                part = got.result()
                if part is _END:
                    self._ended = True
                    break
                yield part
                continue
            got.cancel()
            if self._task in done:  # the app ended (or failed) with parts still to read
                while not self._parts.empty():
                    part = self._parts.get_nowait()
                    if part is _END:
                        self._ended = True
                        break
                    yield part
                if self._ended:
                    break
                error = None if self._task.cancelled() else self._task.exception()
                if self._task.cancelled() or error is not None:
                    raise httpx.ReadError("The agent's answer stopped early.") from error
                self._ended = True  # returned without a last part: what came is all
                break
            raise httpx.ReadTimeout("The agent took too long to send more.")
        # Complete: the app's own work after its answer finishes first, as before.
        await _finish(self._task)

    async def aclose(self) -> None:
        if self._ended:
            await _finish(self._task)  # the whole answer was sent: the app finishes
            return
        await _stop(self._task, self._finished)


async def _finish(task: asyncio.Task) -> None:
    """Wait for an app that has sent its whole answer to return. What goes wrong after the
    answer is the app's to log; only the caller's own cancellation is passed on."""
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    except Exception:
        log.info("a native agent failed after its answer", exc_info=True)


async def _stop(task: asyncio.Task, finished: asyncio.Event) -> None:
    """The client went away: the app hears a disconnect and its task is cancelled."""
    finished.set()
    if task.done():
        if not task.cancelled():
            task.exception()  # retrieved: never logged as unhandled
        return
    task.cancel()
    await asyncio.wait({task})  # never raises the task's error; a cancelled caller's, yes
    if not task.cancelled():
        task.exception()
