"""The gateway's OpenAI-wire path: convert, call, convert back, record exactly once."""

import json
import logging
from collections.abc import Awaitable, Callable

import anyio
import httpx
from fastapi import Request, Response
from fastapi.responses import JSONResponse

from zerolag.http import anthropic_error
from zerolag.proxy import upstream
from zerolag.proxy.metered import (
    UNREACHABLE,
    UPSTREAM_BOUND_S,
    Checked,
    MeteredStream,
    estimate,
    may_have_reached_provider,
    record_fresh,
    record_upstream_failure,
    run_to_completion,
    stream_finisher,
    with_cost,
)
from zerolag.proxy.metering import Usage
from zerolag.proxy.openai_compat.request import to_openai_request
from zerolag.proxy.openai_compat.response import error_from_openai, from_openai_response
from zerolag.proxy.openai_compat.stream import StreamTranslator

_UNREADABLE_REPLY = "The model provider returned an unreadable reply"
_STREAM_ENDED = (
    b'event: error\ndata: {"type":"error","error":{"type":"api_error",'
    b'"message":"The model provider stream ended unexpectedly"}}\n\n'
)

log = logging.getLogger(__name__)

Send = Callable[[dict], Awaitable[httpx.Response]]


async def handle_openai(request: Request, checked: Checked, started: float) -> Response:
    if checked.parsed.get("stream") is True:
        return await _stream(request, checked, started)
    return await run_to_completion(lambda: _nonstream(request, checked, started))


def _headers(response: httpx.Response) -> dict[str, str]:
    request_id = response.headers.get("x-request-id")
    return {"request-id": request_id} if request_id else {}


async def _send_with_retries(send: Send, checked: Checked, *, stream: bool) -> httpx.Response:
    """At most one retry each, before any byte reaches the caller: a 400 naming
    `stream_options` drops it; a 400 naming `reasoning_effort` drops it."""
    include_usage, reasoning_off = True, None
    while True:
        payload = to_openai_request(
            checked.parsed,
            checked.model,
            checked.route,
            include_usage=include_usage,
            reasoning_off=reasoning_off,
        )
        response = await send(payload)
        if response.status_code != 400:
            return response
        if stream:
            try:
                await response.aread()
            except BaseException:
                await response.aclose()
                raise
        text = response.content
        if include_usage and "stream_options" in payload and b"stream_options" in text:
            include_usage = False
        elif (
            reasoning_off is None and "reasoning_effort" in payload and b"reasoning_effort" in text
        ):
            reasoning_off = False
        else:
            return response
        await response.aclose()


def _output_chars(message: dict) -> int:
    chars = 0
    for block in message["content"]:
        if block["type"] == "text":
            chars += len(block["text"])
        elif block["type"] == "tool_use":
            chars += len(json.dumps(block["input"]))
    return chars


async def _nonstream(request: Request, checked: Checked, started: float) -> Response:
    client, route = request.app.state.upstream, checked.route
    response, failure = None, None
    with anyio.move_on_after(UPSTREAM_BOUND_S) as bound:
        try:
            response = await _send_with_retries(
                lambda payload: upstream.forward_openai(client, route, payload),
                checked,
                stream=False,
            )
        except httpx.HTTPError as exc:
            log.warning("model provider request failed: %s", type(exc).__name__)
            failure = exc
    if bound.cancelled_caught or response is None:
        if bound.cancelled_caught:
            log.warning("model provider request exceeded %ss", UPSTREAM_BOUND_S)
        # Cut off after the request may have reached the provider (which may bill): estimate.
        billable = failure is None or may_have_reached_provider(failure)
        await record_upstream_failure(request, checked, started, streamed=False, billable=billable)
        return anthropic_error(502, "api_error", UNREACHABLE)

    headers = _headers(response)
    if response.status_code != 200:
        status, type_, message = error_from_openai(response.status_code, response.content)
        await record_fresh(request, checked, Usage(), status, started, streamed=False)
        return anthropic_error(status, type_, message, headers=headers)

    try:
        message, usage = from_openai_response(response.json(), checked.model.id)
        output_chars = _output_chars(message)
    except Exception as exc:  # noqa: BLE001 - a malformed reply must be recorded, never a 500
        log.warning("model provider returned an unreadable reply: %s", type(exc).__name__)
        # The provider answered 200, so it may have billed: record an estimate.
        usage = estimate(checked.parsed, len(response.text))
        await record_fresh(request, checked, usage, 502, started, streamed=False, estimated=True)
        return anthropic_error(502, "api_error", _UNREADABLE_REPLY, headers=headers)

    estimated = usage is None
    if usage is None:
        usage = estimate(checked.parsed, output_chars)
    cost = await record_fresh(
        request, checked, usage, 200, started, streamed=False, estimated=estimated
    )
    return JSONResponse(message, headers=with_cost(headers, cost))


async def _stream(request: Request, checked: Checked, started: float) -> Response:
    client, route = request.app.state.upstream, checked.route
    try:
        response = await _send_with_retries(
            lambda payload: upstream.open_stream_openai(client, route, payload),
            checked,
            stream=True,
        )
    except httpx.HTTPError as exc:
        log.warning("model provider stream request failed: %s", type(exc).__name__)
        await record_fresh(request, checked, Usage(), 502, started, streamed=True)
        return anthropic_error(502, "api_error", UNREACHABLE)

    headers = _headers(response)
    if response.status_code != 200:
        try:
            await response.aread()
        except httpx.HTTPError as exc:
            log.warning("reading the model provider error body failed: %s", type(exc).__name__)
            await record_fresh(request, checked, Usage(), 502, started, streamed=True)
            return anthropic_error(502, "api_error", UNREACHABLE)
        finally:
            await response.aclose()
        status, type_, message = error_from_openai(response.status_code, response.content)
        await record_fresh(request, checked, Usage(), status, started, streamed=True)
        return anthropic_error(status, type_, message, headers=headers)

    headers["content-type"] = "text/event-stream"
    translator = StreamTranslator(checked.model.id)

    async def record_usage() -> None:
        # The provider's own counts when it sent them; otherwise an estimate, never $0.
        if translator.saw_usage:
            usage, estimated = translator.usage, False
        else:
            usage, estimated = estimate(checked.parsed, translator.output_chars), True
        await record_fresh(
            request, checked, usage, 200, started, streamed=True, estimated=estimated
        )

    finish = stream_finisher(response.aclose, record_usage)

    async def body():
        try:
            failed = False
            try:
                async for chunk in response.aiter_bytes():
                    if out := translator.feed(chunk):
                        yield out
            except httpx.HTTPError as exc:
                log.warning("model provider stream failed: %s", type(exc).__name__)
                failed = True
            if translator.errored:
                pass  # the translator already sent the provider's error event
            elif failed and not translator.finished:
                yield _STREAM_ENDED
            elif tail := translator.close():
                yield tail
        finally:
            await finish()

    return MeteredStream(body(), finish, status_code=200, headers=headers)
