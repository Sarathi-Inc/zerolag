"""The gateway's provider-neutral path, and the old path kept as an alias."""

import anthropic
import httpx
import httpx2
from test_proxy import _counting, _events, _message, _setup
from test_proxy_openai import FIXTURE, _completion, _sse

GATEWAY = "/gateway/v1/messages"
OLD = "/proxy/anthropic/v1/messages"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5}


def _sdk(app, token: str, base: str) -> tuple[httpx2.AsyncClient, anthropic.AsyncAnthropic]:
    http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test")
    sdk = anthropic.AsyncAnthropic(
        base_url=f"http://test{base}", api_key=token, http_client=http, max_retries=0
    )
    return http, sdk


async def test_gateway_path_serves_claude_and_openai(app, client, upstream_mock):
    token, _, _ = await _setup(app)

    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(
        GATEWAY,
        headers={"x-api-key": token},
        json={
            "model": "claude-haiku-5-5",
            "max_tokens": 10,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert r.status_code == 200
    assert seen[0].url.path == "/v1/messages"

    seen = _counting(upstream_mock, httpx.Response(200, json=_completion(usage=USAGE)))
    r = await client.post(
        GATEWAY,
        headers={"x-api-key": token},
        json={
            "model": "openai/gpt-6-luna",
            "max_tokens": 10,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert r.status_code == 200
    assert r.json()["model"] == "openai/gpt-6-luna"
    assert seen[0].url.path.endswith("/chat/completions")
    assert len(await _events(app)) == 2


async def test_official_sdk_with_gateway_base_url_streams(app, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, _sse(FIXTURE))
    http, sdk = _sdk(app, token, "/gateway")
    async with (
        http,
        sdk.messages.stream(
            model="openai/gpt-6-luna",
            max_tokens=100,
            messages=[{"role": "user", "content": "weather?"}],
        ) as stream,
    ):
        final = await stream.get_final_message()
    assert any(b.type == "tool_use" for b in final.content)
    assert len(await _events(app)) == 1


async def test_old_path_still_works(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(
        OLD,
        headers={"x-api-key": token},
        json={
            "model": "claude-haiku-5-5",
            "max_tokens": 10,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert r.status_code == 200


async def test_only_the_gateway_path_is_documented(client):
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert GATEWAY in paths
    assert OLD not in paths
