import asyncio
import contextlib
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import anthropic
import httpx
import httpx2
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL
from test_proxy import _counting, _events, _message, _setup

from zerolag.app import create_app
from zerolag.config import Settings
from zerolag.models_catalog.catalog import Catalog

URL = "/proxy/anthropic/v1/messages"
LUNA = "openai/gpt-6-luna"
HAIKU_ID = "anthropic/claude-haiku-5-5"
FIXTURE = (Path(__file__).parent / "fixtures" / "openai_stream_tool.sse").read_bytes()
WEATHER_TOOL = {
    "name": "get_weather",
    "description": "Weather for a city",
    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
}


def _body(model: str = LUNA, **extra) -> dict:
    return {
        "model": model,
        "max_tokens": 100,
        "messages": [{"role": "user", "content": "hi there"}],
        **extra,
    }


def _completion(text: str = "hello", usage: dict | None = None) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "gpt-6-luna",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": usage,
    }


def _chunk(delta: dict | None = None, finish=None, usage=None) -> bytes:
    data = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        "usage": usage,
    }
    return b"data: " + json.dumps(data).encode() + b"\n\n"


DONE = b"data: [DONE]\n\n"
NO_USAGE = _chunk({"content": "Hello "}) + _chunk({"content": "world"}, finish="stop") + DONE


def _sse(body: bytes, status: int = 200, headers: dict | None = None) -> httpx.Response:
    async def chunks():
        for i in range(0, len(body), 64):
            yield body[i : i + 64]

    return httpx.Response(
        status,
        content=chunks(),
        headers={"content-type": "text/event-stream", **(headers or {})},
    )


def _sse_events(raw: bytes) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split(b"\n\n"):
        name = data = None
        for line in block.split(b"\n"):
            if line.startswith(b"event: "):
                name = line[7:].decode()
            elif line.startswith(b"data: "):
                data = json.loads(line[6:])
        if name:
            out.append((name, data))
    return out


def _assert_no_caller_secrets(request: httpx.Request, token: str) -> None:
    dumped = json.dumps(dict(request.headers)).lower()
    assert "x-api-key" not in request.headers
    assert "zlm_" not in dumped
    assert token.lower() not in dumped
    assert "test-upstream-key" not in dumped  # the Anthropic key never goes to OpenAI


def _sdk(app, token: str, http) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(
        base_url="http://test/proxy/anthropic", api_key=token, http_client=http, max_retries=0
    )


async def _wait_events(app, n: int = 1, tries: int = 40):
    events = []
    for _ in range(tries):
        events = await _events(app)
        if len(events) >= n:
            break
        await asyncio.sleep(0.05)
    return events


async def test_openai_nonstream_roundtrip(app, upstream_mock):
    token, _, _ = await _setup(app)
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 200,
        "prompt_tokens_details": {"cached_tokens": 100},
    }
    seen = _counting(
        upstream_mock,
        httpx.Response(
            200,
            json=_completion("hi from luna", usage),
            headers={"x-request-id": "req_oa", "x-secret": "no"},
        ),
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as http:
        raw = await _sdk(app, token, http).messages.with_raw_response.create(
            model=LUNA, max_tokens=100, messages=[{"role": "user", "content": "hi"}]
        )
        msg = await raw.parse()
    assert isinstance(msg, anthropic.types.Message)
    assert msg.content[0].text == "hi from luna"
    assert msg.model == LUNA
    assert raw.headers["request-id"] == "req_oa"
    assert "x-secret" not in raw.headers
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST"
    assert req.url.path == "/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer test-openai-key"
    assert req.headers["content-type"] == "application/json"
    assert json.loads(req.content)["model"] == "gpt-6-luna"
    _assert_no_caller_secrets(req, token)
    events = await _events(app)
    assert len(events) == 1
    e = events[0]
    assert e.model_id == LUNA
    assert (e.input_tokens, e.cache_read_tokens, e.output_tokens) == (900, 100, 200)
    # 900*0.10 + 100*0.01 + 200*0.50 per 1M
    assert e.cost_usd == Decimal("0.000191")
    assert e.estimated is False
    assert e.status_code == 200
    assert e.streamed is False


async def test_openai_stream_tool_call_via_sdk(app, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, _sse(FIXTURE, headers={"x-request-id": "req_s"}))
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http,
        _sdk(app, token, http).messages.stream(
            model=LUNA,
            max_tokens=100,
            tools=[WEATHER_TOOL],
            messages=[{"role": "user", "content": "weather in Paris?"}],
        ) as stream,
    ):
        final = await stream.get_final_message()
    tool_blocks = [b for b in final.content if b.type == "tool_use"]
    assert len(tool_blocks) == 1
    assert tool_blocks[0].name == "get_weather"
    assert tool_blocks[0].input == {"city": "Paris", "unit": "c"}
    assert final.stop_reason == "tool_use"
    sent = json.loads(seen[0].content)
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["reasoning_effort"] == "none"
    _assert_no_caller_secrets(seen[0], token)
    events = await _events(app)
    assert len(events) == 1
    e = events[0]
    assert e.streamed is True
    assert e.estimated is False
    assert (e.input_tokens, e.cache_read_tokens, e.output_tokens) == (100, 20, 30)


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
async def test_openai_stream_disconnect_metered_once(app, upstream_mock, spec):
    token, _, _ = await _setup(app)
    closed = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _chunk({"content": "a"})
            yield _chunk({"content": "b"})
            yield _chunk({"content": "c"})
            await asyncio.Event().wait()

        async def aclose(self):
            closed.append(True)

    _counting(
        upstream_mock,
        httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"}),
    )
    payload = json.dumps(_body(stream=True)).encode()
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
    with contextlib.suppress(Exception):
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
    events = await _wait_events(app)
    assert len(events) == 1
    assert events[0].streamed is True
    assert events[0].estimated is True
    assert events[0].input_tokens >= 1
    assert events[0].output_tokens >= 1
    assert closed == [True]
    await asyncio.sleep(0.2)
    assert len(await _events(app)) == 1


async def test_openai_no_usage_records_estimate(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, _sse(NO_USAGE))
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    assert r.status_code == 200
    names = [n for n, _ in _sse_events(r.content)]
    assert names[0] == "message_start"
    assert names[-2:] == ["message_delta", "message_stop"]
    events = await _events(app)
    assert len(events) == 1
    e = events[0]
    assert e.estimated is True
    assert e.output_tokens == 6  # "Hello world" = 11 chars / 2, rounded up
    assert e.input_tokens == 4  # "hi there" = 8 chars / 2
    assert e.cost_usd > 0


async def test_openai_stream_options_retry(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            err = {"error": {"message": "Unrecognized request argument: stream_options"}}
            return httpx.Response(400, json=err)
        return _sse(NO_USAGE)

    upstream_mock.handler = handler
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    assert r.status_code == 200
    assert [n for n, _ in _sse_events(r.content)][-1] == "message_stop"
    assert len(seen) == 2
    assert "stream_options" in json.loads(seen[0].content)
    second = json.loads(seen[1].content)
    assert "stream_options" not in second
    assert second["stream"] is True
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True
    assert events[0].status_code == 200


async def test_openai_reasoning_effort_retry(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = []
    usage = {"prompt_tokens": 10, "completion_tokens": 5}

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            err = {"error": {"message": "reasoning_effort is not supported with this model"}}
            return httpx.Response(400, json=err)
        return httpx.Response(200, json=_completion("ok", usage))

    upstream_mock.handler = handler
    r = await client.post(URL, json=_body(tools=[WEATHER_TOOL]), headers={"x-api-key": token})
    assert r.status_code == 200
    assert len(seen) == 2
    assert json.loads(seen[0].content)["reasoning_effort"] == "none"
    assert "reasoning_effort" not in json.loads(seen[1].content)
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is False


async def test_openai_retry_happens_at_most_once(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    err = {"error": {"message": "bad stream_options"}}
    seen = _counting(upstream_mock, httpx.Response(400, json=err))
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    assert r.status_code == 400
    assert r.json()["error"] == {"type": "invalid_request_error", "message": "bad stream_options"}
    assert len(seen) == 2
    assert len(await _events(app)) == 1


async def test_openai_unsupported_feature_400(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_completion()))
    body = _body(thinking={"type": "enabled", "budget_tokens": 1024})
    r = await client.post(URL, json=body, headers={"x-api-key": token})
    assert r.status_code == 400
    assert r.json()["error"] == {
        "type": "invalid_request_error",
        "message": "'thinking' is not supported for model 'openai/gpt-6-luna'",
    }
    assert seen == []
    assert await _events(app) == []


async def test_openai_bad_request_and_malformed_body_400(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_completion()))
    h = {"x-api-key": token}
    r = await client.post(URL, json=_body(tool_choice={"type": "any"}), headers=h)
    assert r.status_code == 400
    assert r.json()["error"]["message"] == "tool_choice requires tools"
    for bad in ({"messages": "hi"}, {"messages": [{"role": "user", "content": [5]}]}):
        r = await client.post(URL, json={**_body(), **bad}, headers=h)
        assert r.status_code == 400, bad
        assert r.json()["error"] == {
            "type": "invalid_request_error",
            "message": "Malformed request body",
        }
    assert seen == []
    assert await _events(app) == []


@pytest.mark.parametrize(("model", "limit"), [(LUNA, 32000), (HAIKU_ID, 128000)])
async def test_max_tokens_above_model_limit_400(app, client, upstream_mock, model, limit):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_completion()))
    body = {**_body(model), "max_tokens": limit + 1}
    r = await client.post(URL, json=body, headers={"x-api-key": token})
    assert r.status_code == 400
    assert r.json()["error"] == {
        "type": "invalid_request_error",
        "message": f"max_tokens exceeds this model's limit of {limit}",
    }
    assert seen == []


async def test_openai_provider_401_is_502(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(
        upstream_mock,
        httpx.Response(401, json={"error": {"message": "Incorrect API key provided: sk-..."}}),
    )
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"] == {
        "type": "api_error",
        "message": "The model provider rejected Zerolag's credentials",
    }
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502


async def test_openai_stream_provider_error_status(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(429, json={"error": {"message": "slow down"}}))
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    assert r.status_code == 429
    assert r.json()["error"] == {"type": "rate_limit_error", "message": "slow down"}
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 429
    assert events[0].streamed is True


@pytest.mark.parametrize("stream", [False, True])
async def test_openai_upstream_unreachable(app, client, upstream_mock, stream):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.ConnectError("boom"))
    r = await client.post(URL, json=_body(stream=stream), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].estimated is False  # connect failure: never sent, nothing to bill
    assert events[0].cost_usd == Decimal(0)


@pytest.mark.parametrize(
    "exc",
    [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("cut"), httpx.ReadError("reset")],
)
async def test_openai_nonstream_failure_after_send_records_estimate(
    app, client, upstream_mock, exc
):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, exc)
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].estimated is True
    assert events[0].input_tokens == 4
    assert events[0].cost_usd > 0


@pytest.mark.parametrize("exc", [httpx.ConnectTimeout("t"), httpx.PoolTimeout("p")])
async def test_openai_connect_phase_failure_is_zero(app, client, upstream_mock, exc):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, exc)
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is False
    assert events[0].cost_usd == Decimal(0)


async def test_openai_base_url_override(settings, upstream_mock):
    application = create_app(
        settings,
        upstream=upstream_mock.client,
        provider_keys={"openai": "test-openai-key"},
        base_urls={"openai": "http://mock.local/v1"},
    )
    try:
        token, _, _ = await _setup(application)
        seen = []

        def handler(request):
            seen.append(request)
            if json.loads(request.content).get("stream"):
                return _sse(NO_USAGE)
            return httpx.Response(200, json=_completion("x", None))

        upstream_mock.handler = handler
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        ) as c:
            for stream in (False, True):
                r = await c.post(URL, json=_body(stream=stream), headers={"x-api-key": token})
                assert r.status_code == 200
        assert [str(r.url) for r in seen] == ["http://mock.local/v1/chat/completions"] * 2
        assert {r.url.host for r in seen} == {"mock.local"}
    finally:
        await application.state.engine.dispose()


async def test_openai_stream_open_failures_logged(app, client, upstream_mock, caplog):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.ConnectError("boom secret-body"))
    with caplog.at_level("WARNING"):
        await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})

    async def broken():
        yield b'{"error": secret-body'
        raise httpx.ReadError("reset secret-body")

    _counting(upstream_mock, httpx.Response(500, content=broken()))
    with caplog.at_level("WARNING"):
        await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    messages = [r.getMessage() for r in caplog.records if r.name.endswith("gateway")]
    assert any("stream" in m and "ConnectError" in m for m in messages), messages
    assert any("error body" in m and "ReadError" in m for m in messages), messages
    assert "secret-body" not in "\n".join(messages)
    assert token not in "\n".join(messages)


@pytest_asyncio.fixture
async def keyless_app(upstream_mock):
    settings = Settings(_env_file=None, database_url=TEST_DB_URL, anthropic_api_key="")
    application = create_app(settings, upstream=upstream_mock.client, provider_keys={})
    yield application
    await application.state.engine.dispose()


@pytest.mark.parametrize("model", [LUNA, HAIKU_ID, "claude-haiku-5-5"])
async def test_unrouted_model_503(keyless_app, upstream_mock, model):
    token, _, _ = await _setup(keyless_app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_completion()))
    provider = model.split("/")[0] if "/" in model else "anthropic"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=keyless_app), base_url="http://test"
    ) as c:
        for stream in (False, True):
            r = await c.post(URL, json=_body(model, stream=stream), headers={"x-api-key": token})
            assert r.status_code == 503
            assert r.headers["x-should-retry"] == "false"
            assert r.json()["error"] == {
                "type": "api_error",
                "message": f"Zerolag has no key configured for provider '{provider}'",
            }
    assert seen == []
    assert await _events(keyless_app) == []


async def test_malformed_200_is_recorded(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, content=b"<html>not json</html>"))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"] == {
        "type": "api_error",
        "message": "The model provider returned an unreadable reply",
    }
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True
    assert events[0].status_code == 502
    assert events[0].input_tokens >= 1
    assert events[0].cost_usd > 0


async def test_openai_nonstream_without_usage_is_estimated(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_completion("abcd", None)))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    assert r.json()["content"] == [{"type": "text", "text": "abcd"}]
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True
    assert (events[0].input_tokens, events[0].output_tokens) == (4, 2)


async def test_estimate_input_floor_is_one(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_completion("", None)))
    body = {**_body(), "messages": [{"role": "user", "content": ""}]}
    r = await client.post(URL, json=body, headers={"x-api-key": token})
    assert r.status_code == 200
    events = await _events(app)
    assert events[0].estimated is True
    assert events[0].input_tokens == 1  # R8 floor (1 Luna token still rounds to $0.000000)


async def test_openai_mid_stream_failure_sends_error_event(app, client, upstream_mock):
    token, _, _ = await _setup(app)

    async def broken():
        yield _chunk({"content": "partial"})
        raise httpx.ReadError("connection reset")

    _counting(
        upstream_mock,
        httpx.Response(200, content=broken(), headers={"content-type": "text/event-stream"}),
    )
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    events_out = _sse_events(r.content)
    names = [n for n, _ in events_out]
    assert "message_stop" not in names
    assert "message_delta" not in names
    assert events_out[-1] == (
        "error",
        {
            "type": "error",
            "error": {
                "type": "api_error",
                "message": "The model provider stream ended unexpectedly",
            },
        },
    )
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True
    assert events[0].output_tokens == 4  # "partial" = 7 chars


async def test_openai_provider_error_chunk_not_closed(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    body = (
        _chunk({"content": "x"})
        + b'data: {"error": {"message": "boom", "type": "server_error"}}\n\n'
    )
    _counting(upstream_mock, _sse(body))
    r = await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    names = [n for n, _ in _sse_events(r.content)]
    assert names[-1] == "error"
    assert "message_stop" not in names
    assert names.count("error") == 1
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True


async def test_openrouter_fee_multiplier_applied(settings, upstream_mock):
    application = create_app(
        settings, upstream=upstream_mock.client, provider_keys={"openrouter": "test-or-key"}
    )
    catalog = application.state.catalog
    model = next(
        m for m in catalog.models if m.provider == "qwen" and m.openrouter_model is not None
    )
    # every non-OpenAI/Anthropic model ships disabled; enable one for this app only
    application.state.catalog = Catalog(
        [replace(m, enabled=True) if m.id == model.id else m for m in catalog.models],
        catalog.providers,
    )
    try:
        token, _, _ = await _setup(application)
        usage = {"prompt_tokens": 1_000_000, "completion_tokens": 0}
        seen = _counting(upstream_mock, httpx.Response(200, json=_completion("x", usage)))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        ) as c:
            r = await c.post(URL, json=_body(model.id), headers={"x-api-key": token})
        assert r.status_code == 200
        assert seen[0].url.host == "openrouter.ai"
        assert seen[0].headers["authorization"] == "Bearer test-or-key"
        assert json.loads(seen[0].content)["model"] == model.openrouter_model
        events = await _events(application)
        assert events[0].model_id == model.id
        assert events[0].cost_usd == (model.input_per_mtok * Decimal("1.06")).quantize(
            Decimal("0.000001")
        )
    finally:
        await application.state.engine.dispose()


async def test_anthropic_catalog_id_rewritten(app, client, upstream_mock, settings):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(URL, json=_body(HAIKU_ID), headers={"x-api-key": token})
    assert r.status_code == 200
    assert seen[0].url.path == "/v1/messages"
    assert json.loads(seen[0].content)["model"] == "claude-haiku-5-5"
    assert seen[0].headers["x-api-key"] == settings.anthropic_api_key.get_secret_value()
    assert "test-openai-key" not in json.dumps(dict(seen[0].headers))
    events = await _events(app)
    assert events[0].model_id == HAIKU_ID


async def test_anthropic_bare_name_forwarded_byte_for_byte(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    raw = b'{"model":  "claude-haiku-5-5", "max_tokens": 5, "messages": []}'
    r = await client.post(
        URL, content=raw, headers={"x-api-key": token, "content-type": "application/json"}
    )
    assert r.status_code == 200
    assert seen[0].content == raw


@pytest.mark.parametrize("model", [HAIKU_ID, LUNA])
async def test_nonstream_cancel_still_records(app, client, upstream_mock, model):
    token, _, _ = await _setup(app)
    reached = asyncio.Event()

    async def slow(request):
        reached.set()
        await asyncio.sleep(0.5)
        if model == LUNA:
            return httpx.Response(
                200, json=_completion("x", {"prompt_tokens": 7, "completion_tokens": 3})
            )
        return httpx.Response(200, json=_message({"input_tokens": 7, "output_tokens": 3}))

    upstream_mock.handler = slow
    task = asyncio.create_task(client.post(URL, json=_body(model), headers={"x-api-key": token}))
    await asyncio.wait_for(reached.wait(), timeout=2)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    events = await _wait_events(app, tries=40)
    assert len(events) == 1
    assert (events[0].input_tokens, events[0].output_tokens) == (7, 3)


@pytest.mark.parametrize("model", [HAIKU_ID, LUNA])
async def test_stream_error_body_decoding_error_recorded(app, client, upstream_mock, model):
    token, _, _ = await _setup(app)

    async def broken():
        yield b'{"error": '
        raise httpx.DecodingError("bad gzip")

    _counting(upstream_mock, httpx.Response(529, content=broken()))
    r = await client.post(URL, json=_body(model, stream=True), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].streamed is True


async def test_openai_timeout_bound_records_estimate(app, client, upstream_mock, monkeypatch):
    from zerolag.proxy.openai_compat import gateway

    monkeypatch.setattr(gateway, "UPSTREAM_BOUND_S", 0.1)
    token, _, _ = await _setup(app)

    async def hang(request):
        await asyncio.sleep(5)

    upstream_mock.handler = hang
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].estimated is True
    assert events[0].input_tokens == 4
    assert events[0].cost_usd == Decimal("0.000001")


async def test_openai_failures_logged_without_secrets(app, client, upstream_mock, caplog):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, content=b"<html>secret-body</html>"))
    with caplog.at_level("WARNING"):
        await client.post(URL, json=_body(), headers={"x-api-key": token})

    async def broken():
        yield _chunk({"content": "partial"})
        raise httpx.ReadError("connection reset secret-body")

    _counting(
        upstream_mock,
        httpx.Response(200, content=broken(), headers={"content-type": "text/event-stream"}),
    )
    with caplog.at_level("WARNING"):
        await client.post(URL, json=_body(stream=True), headers={"x-api-key": token})
    messages = [r.getMessage() for r in caplog.records if r.name.endswith("gateway")]
    assert any("unreadable" in m and "JSONDecodeError" in m for m in messages), messages
    assert any("stream" in m and "ReadError" in m for m in messages), messages
    logged = "\n".join(messages)
    for secret in ("secret-body", token, "test-openai-key"):
        assert secret not in logged


async def test_openai_reasoning_off_without_tools_and_retry(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = []
    usage = {"prompt_tokens": 3, "completion_tokens": 1}

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            err = {"error": {"message": "Unsupported parameter: reasoning_effort"}}
            return httpx.Response(400, json=err)
        return httpx.Response(200, json=_completion("ok", usage))

    upstream_mock.handler = handler
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    assert json.loads(seen[0].content)["reasoning_effort"] == "none"
    assert "reasoning_effort" not in json.loads(seen[1].content)
