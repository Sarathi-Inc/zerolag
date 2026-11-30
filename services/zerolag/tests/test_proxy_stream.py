import asyncio
import contextlib
import json
from decimal import Decimal

import anthropic
import httpx
import httpx2
import pytest
from test_proxy import HAIKU, SONNET, URL, _body, _counting, _events, _setup


def _ev(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


def _start(model: str = SONNET) -> bytes:
    return _ev(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 25, "output_tokens": 1},
            },
        },
    )


def _block_start() -> bytes:
    return _ev(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
    )


def _delta(text: str) -> bytes:
    return _ev(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
    )


FULL = b"".join(
    [
        _start(),
        _block_start(),
        _delta("Hel"),
        _delta("lo"),
        _ev("content_block_stop", {"type": "content_block_stop", "index": 0}),
        _ev(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 42},
            },
        ),
        _ev("message_stop", {"type": "message_stop"}),
    ]
)


def _sse(body: bytes) -> httpx.Response:
    async def chunks():
        for i in range(0, len(body), 64):
            yield body[i : i + 64]

    return httpx.Response(
        200,
        content=chunks(),
        headers={
            "content-type": "text/event-stream",
            "request-id": "req_s",
            "x-secret": "no",
        },
    )


def _stream_body(model: str = SONNET) -> dict:
    return {**_body(model), "stream": True}


async def test_stream_passthrough_and_meter(app, client, upstream_mock):
    token, owner_id, _ = await _setup(app)
    _counting(upstream_mock, _sse(FULL))
    r = await client.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    assert r.content == FULL
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["request-id"] == "req_s"
    assert "x-secret" not in r.headers
    events = await _events(app)
    assert len(events) == 1
    e = events[0]
    assert e.input_tokens == 25
    assert e.output_tokens == 42
    assert e.streamed is True
    assert e.owner_id == owner_id
    assert e.cost_usd == Decimal("0.000470")  # 25*2/1e6 + 42*10/1e6
    assert e.cost_usd > 0


async def test_stream_with_official_sdk(app, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, _sse(FULL))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as http:
        sdk = anthropic.AsyncAnthropic(
            base_url="http://test/proxy/anthropic",
            api_key=token,
            http_client=http,
            max_retries=0,
        )
        async with sdk.messages.stream(
            model=SONNET, max_tokens=10, messages=[{"role": "user", "content": "hi"}]
        ) as stream:
            final = await stream.get_final_message()
    assert final.usage.output_tokens == 42
    assert final.content[0].text == "Hello"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].streamed is True


async def test_stream_upstream_error_event_metered(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    err = _ev(
        "error",
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    )
    body = _start() + err
    _counting(upstream_mock, _sse(body))
    r = await client.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.content == body
    events = await _events(app)
    assert len(events) == 1
    assert events[0].input_tokens == 25
    assert events[0].streamed is True


async def test_stream_non_200_passes_through_and_records(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    _counting(upstream_mock, httpx.Response(529, json=err))
    r = await client.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.status_code == 529
    assert r.json() == err
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 529
    assert events[0].cost_usd == Decimal(0)


async def test_stream_upstream_unreachable(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.ConnectError("boom"))
    r = await client.post(URL, json=_stream_body(HAIKU), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502


async def test_stream_client_disconnect_still_metered(app, upstream_mock):
    token, _, _ = await _setup(app)
    never = asyncio.Event()

    async def upstream_bytes():
        yield _start() + _block_start()
        yield _delta("Hel")
        await never.wait()
        yield b"unreachable"

    _counting(
        upstream_mock,
        httpx.Response(
            200, content=upstream_bytes(), headers={"content-type": "text/event-stream"}
        ),
    )
    payload = json.dumps(_stream_body()).encode()
    sent: list[dict] = []
    first_chunk = asyncio.Event()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await first_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            first_chunk.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", token.encode()),
            (b"content-length", str(len(payload)).encode()),
        ],
        "server": ("test", 80),
        "client": ("1.2.3.4", 1),
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    assert any(m["type"] == "http.response.body" and m.get("body") for m in sent)

    events = []
    for _ in range(40):
        events = await _events(app)
        if events:
            break
        await asyncio.sleep(0.05)
    assert len(events) == 1
    assert events[0].input_tokens == 25
    assert events[0].streamed is True
    await asyncio.sleep(0.2)
    assert len(await _events(app)) == 1  # exactly once


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
async def test_stream_disconnect_while_send_blocked(app, upstream_mock, spec):
    token, _, _ = await _setup(app)
    closed = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _start()
            yield _delta("a")
            yield _delta("b")
            await asyncio.Event().wait()

        async def aclose(self):
            closed.append(True)

    _counting(
        upstream_mock,
        httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"}),
    )
    payload = json.dumps(_stream_body()).encode()
    calls = 0
    gone = asyncio.Event()

    async def receive():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": payload, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    nbody = 0

    async def send(m):
        nonlocal nbody
        if m["type"] == "http.response.body":
            nbody += 1
            if nbody == 2:
                gone.set()
                if spec == "2.4":
                    raise OSError("client gone")
                await asyncio.Event().wait()  # write buffer full

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-api-key", token.encode()),
            (b"content-length", str(len(payload)).encode()),
        ],
        "server": ("test", 80),
        "client": ("1.2.3.4", 1),
    }
    with contextlib.suppress(Exception):  # 2.4 surfaces the disconnect as an error
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
    events = []
    for _ in range(40):
        events = await _events(app)
        if events:
            break
        await asyncio.sleep(0.05)
    assert len(events) == 1
    assert events[0].input_tokens == 25
    assert closed == [True]
    await asyncio.sleep(0.2)
    assert len(await _events(app)) == 1


async def test_stream_metered_with_a_single_pooled_connection(small_pool_app, upstream_mock):
    token, _, _ = await _setup(small_pool_app)
    _counting(upstream_mock, _sse(FULL))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=small_pool_app), base_url="http://test", timeout=30
    ) as c:
        r = await c.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    assert r.content == FULL
    events = await _events(small_pool_app)
    assert len(events) == 1
    assert events[0].output_tokens == 42
    assert events[0].streamed is True


async def test_stream_non_200_body_read_failure_is_502_and_recorded(app, client, upstream_mock):
    token, _, _ = await _setup(app)

    async def broken():
        yield b'{"type": "error"'
        raise httpx.ReadError("connection reset")

    _counting(upstream_mock, httpx.Response(529, content=broken()))
    r = await client.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["type"] == "api_error"
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].cost_usd == Decimal(0)
    assert events[0].streamed is True


async def test_streamed_response_has_no_cost_header(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, _sse(FULL))
    r = await client.post(URL, json=_stream_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    assert "x-zerolag-cost-usd" not in r.headers
