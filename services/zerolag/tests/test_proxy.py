import asyncio
import json
import time
from datetime import UTC, datetime
from decimal import Decimal

import anthropic
import httpx
import httpx2
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, issue_token

URL = "/proxy/anthropic/v1/messages"
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
OPUS = "claude-opus-5-5"


def _message(usage: dict | None = None) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": HAIKU,
        "content": [{"type": "text", "text": "hi"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": usage if usage is not None else {"input_tokens": 0, "output_tokens": 0},
    }


def _body(model: str = HAIKU) -> dict:
    return {"model": model, "max_tokens": 10, "messages": [{"role": "user", "content": "hi"}]}


async def _setup(app, email="a@example.com", agent_id=None):
    async with app.state.sessionmaker() as s:
        user = User(email=email, password_hash="x")
        s.add(user)
        await s.flush()
        plaintext, row = await issue_token(
            s, user.id, "agent" if agent_id else "dev", "t", agent_id
        )
        await s.commit()
        return plaintext, user.id, row.id


async def _seed_event(app, owner_id, token_id, cost):
    async with app.state.sessionmaker() as s:
        s.add(
            UsageEvent(
                owner_id=owner_id,
                token_id=token_id,
                model_id="anthropic/claude-haiku-5-5",
                cost_usd=Decimal(cost),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=datetime.now(UTC),
            )
        )
        await s.commit()


async def _events(app):
    async with app.state.sessionmaker() as s:
        return list((await s.scalars(select(UsageEvent))).all())


def _counting(upstream_mock, response):
    seen = []

    def handler(request):
        seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    upstream_mock.handler = handler
    return seen


async def test_proxy_forwards_and_meters(app, client, upstream_mock, settings):
    token, owner_id, _ = await _setup(app)
    payload = _message({"input_tokens": 1000, "output_tokens": 200})
    seen = _counting(
        upstream_mock,
        httpx.Response(200, json=payload, headers={"request-id": "req_123", "x-secret": "no"}),
    )
    r = await client.post(URL, json=_body(SONNET), headers={"x-api-key": token})
    assert r.status_code == 200
    assert r.json() == payload
    assert r.headers["request-id"] == "req_123"
    assert "x-secret" not in r.headers
    assert len(seen) == 1
    assert seen[0].headers["x-api-key"] == settings.anthropic_api_key.get_secret_value()
    assert token not in json.dumps(dict(seen[0].headers))
    assert "authorization" not in seen[0].headers
    assert seen[0].headers["anthropic-version"] == "2023-06-01"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].cost_usd == Decimal("0.004000")
    assert events[0].owner_id == owner_id
    assert events[0].status_code == 200
    assert events[0].streamed is False


async def test_proxy_accepts_bearer_and_does_not_forward_it(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(URL, json=_body(), headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert "authorization" not in seen[0].headers
    assert token not in seen[0].headers["x-api-key"]


async def test_proxy_works_with_official_sdk(app, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    # the SDK (>=2) requires its own httpx2 client; the ASGI transport is the same idea
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as http:
        sdk = anthropic.AsyncAnthropic(
            base_url="http://test/proxy/anthropic",
            api_key=token,
            http_client=http,
            max_retries=0,
        )
        msg = await sdk.messages.create(
            model=HAIKU, max_tokens=10, messages=[{"role": "user", "content": "hi"}]
        )
    assert isinstance(msg, anthropic.types.Message)
    assert msg.content[0].text == "hi"


async def test_proxy_rejects_missing_and_revoked_token(app, client, upstream_mock):
    token, _, token_id = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(URL, json=_body())
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"
    assert r.json()["error"]["message"] == "Invalid Zerolag model token"
    r = await client.post(URL, json=_body(), headers={"x-api-key": "zlm_unknown"})
    assert r.status_code == 401
    async with app.state.sessionmaker() as s:
        row = await s.get(ModelToken, token_id)
        row.revoked_at = datetime.now(UTC)
        await s.commit()
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 401
    assert r.json()["type"] == "error"
    assert r.json()["error"]["type"] == "authentication_error"
    assert seen == []


async def test_proxy_rejects_bad_body(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    h = {"x-api-key": token, "content-type": "application/json"}
    for content in (b"not json", b"{}", b"[1]", b'{"model": 5}'):
        r = await client.post(URL, content=content, headers=h)
        assert r.status_code == 400, content
        assert r.json()["error"]["type"] == "invalid_request_error"
    assert seen == []


async def test_proxy_rejects_unknown_and_opus(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(URL, json=_body("gpt-4o"), headers={"x-api-key": token})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"
    assert r.json()["error"]["message"] == "Model 'gpt-4o' is not available on Zerolag"
    r = await client.post(URL, json=_body(OPUS), headers={"x-api-key": token})
    assert r.status_code == 400
    assert r.json()["error"]["message"] == f"Model '{OPUS}' is restricted on Zerolag"
    assert seen == []


async def test_proxy_daily_cap_boundary(app, client, upstream_mock):
    token, owner_id, token_id = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    await _seed_event(app, owner_id, token_id, "19.999999")
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    await _seed_event(app, owner_id, token_id, "0.000001")
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 429
    assert r.headers["x-should-retry"] == "false"
    assert r.json()["error"]["type"] == "rate_limit_error"
    assert r.headers["x-zerolag-limit"] == "daily_limit"
    assert r.json()["error"]["message"].startswith(
        "You've reached your daily spending limit of $20.00. It renews at 00:00 UTC on "
    )
    assert len(seen) == 1


async def _agent_and_builder(app):
    """One owner with an agent token and a builder token."""
    async with app.state.sessionmaker() as s:
        user = User(email="share@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        agent, agent_row = await issue_token(s, user.id, "agent", "t", "agt_1")
        builder, _ = await issue_token(s, user.id, "builder", "t")
        await s.commit()
        return agent, builder, user.id, agent_row.id


async def test_proxy_refuses_agent_over_share(app, client, upstream_mock):
    agent, _, owner_id, token_id = await _agent_and_builder(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    await _seed_event(app, owner_id, token_id, "12.00")
    r = await client.post(URL, json=_body(), headers={"x-api-key": agent})
    assert r.status_code == 429
    assert r.headers["x-should-retry"] == "false"
    assert r.json()["error"]["type"] == "rate_limit_error"
    assert r.headers["x-zerolag-limit"] == "agent_share_limit"
    assert r.json()["error"]["message"].startswith(
        "Deployed agents have used their share of today's limit ($12.00). It renews at "
    )
    assert seen == []


async def test_builder_token_passes_when_agents_used_their_share(app, client, upstream_mock):
    _, builder, owner_id, token_id = await _agent_and_builder(app)
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    await _seed_event(app, owner_id, token_id, "12.00")
    r = await client.post(URL, json=_body(), headers={"x-api-key": builder})
    assert r.status_code == 200


async def test_proxy_agent_rpm_limit(app, client, upstream_mock, monkeypatch, settings):
    monkeypatch.setattr(settings, "agent_rpm_limit", 2)
    agent_token, _, _ = await _setup(app, "agent@example.com", agent_id="agt_1")
    dev_token, _, _ = await _setup(app, "dev@example.com")
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    for _ in range(2):
        r = await client.post(URL, json=_body(), headers={"x-api-key": agent_token})
        assert r.status_code == 200
    r = await client.post(URL, json=_body(), headers={"x-api-key": agent_token})
    assert r.status_code == 429
    assert r.json()["error"]["type"] == "rate_limit_error"
    assert (
        r.json()["error"]["message"] == "Too many requests for this agent. Try again in a minute."
    )
    assert len(seen) == 2
    for _ in range(4):
        r = await client.post(URL, json=_body(), headers={"x-api-key": dev_token})
        assert r.status_code == 200


async def test_another_persons_requests_dont_rate_limit_the_owners_runs(
    app, client, upstream_mock, monkeypatch, settings
):
    """A shared AI employee's per-minute limit is each person's: Rahul's runs on the agent
    never push Priya's into 429."""
    monkeypatch.setattr(settings, "agent_rpm_limit", 2)
    rahul, _, _ = await _setup(app, "rahul@example.com", agent_id="agt_1")
    priya, _, _ = await _setup(app, "priya@example.com", agent_id="agt_1")
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    for _ in range(2):
        r = await client.post(URL, json=_body(), headers={"x-api-key": rahul})
        assert r.status_code == 200
    for _ in range(2):
        r = await client.post(URL, json=_body(), headers={"x-api-key": priya})
        assert r.status_code == 200, r.text
    r = await client.post(URL, json=_body(), headers={"x-api-key": priya})
    assert r.status_code == 429  # her own limit still holds


async def test_preview_token_with_agent_id_is_not_rate_limited(
    app, client, upstream_mock, monkeypatch, settings
):
    monkeypatch.setattr(settings, "agent_rpm_limit", 2)
    async with app.state.sessionmaker() as s:
        user = User(email="p@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        preview, _ = await issue_token(s, user.id, "preview", "t", "agt_1")
        agent, _ = await issue_token(s, user.id, "agent", "t", "agt_1")
        await s.commit()
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    for _ in range(5):  # test traffic is never limited ...
        r = await client.post(URL, json=_body(), headers={"x-api-key": preview})
        assert r.status_code == 200
    for _ in range(2):  # ... and doesn't use up the deployed agent's allowance
        r = await client.post(URL, json=_body(), headers={"x-api-key": agent})
        assert r.status_code == 200
    r = await client.post(URL, json=_body(), headers={"x-api-key": agent})
    assert r.status_code == 429
    assert len(seen) == 7


async def test_proxy_passes_upstream_error_through(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    _counting(upstream_mock, httpx.Response(529, json=err))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 529
    assert r.json() == err
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 529
    assert events[0].cost_usd == Decimal(0)


async def test_proxy_upstream_unreachable(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.ConnectError("boom"))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    assert r.json()["error"]["type"] == "api_error"
    assert r.json()["error"]["message"] == "Could not reach the model provider"
    events = await _events(app)
    assert len(events) == 1
    assert events[0].status_code == 502
    assert events[0].estimated is False  # never sent: nothing to bill
    assert events[0].cost_usd == Decimal(0)


async def test_proxy_rejects_non_boolean_stream(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    for value in (1, "true", None, "yes"):
        r = await client.post(URL, json={**_body(), "stream": value}, headers={"x-api-key": token})
        assert r.status_code == 400, value
        assert r.json()["error"]["type"] == "invalid_request_error"
        assert r.json()["error"]["message"] == "'stream' must be a boolean"
    assert seen == []


async def test_proxy_same_token_calls_run_concurrently(app, client, upstream_mock):
    token, _, _ = await _setup(app)

    async def slow(request):
        await asyncio.sleep(0.5)
        return httpx.Response(200, json=_message({"input_tokens": 1, "output_tokens": 1}))

    upstream_mock.handler = slow
    started = time.monotonic()
    rs = await asyncio.gather(
        *[client.post(URL, json=_body(), headers={"x-api-key": token}) for _ in range(2)]
    )
    elapsed = time.monotonic() - started
    assert [r.status_code for r in rs] == [200, 200]
    assert elapsed < 0.9, f"same-token calls were serialised ({elapsed:.2f}s)"
    assert len(await _events(app)) == 2


async def test_proxy_meters_with_a_single_pooled_connection(small_pool_app, upstream_mock):
    token, _, _ = await _setup(small_pool_app)
    _counting(upstream_mock, httpx.Response(200, json=_message({"input_tokens": 10})))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=small_pool_app), base_url="http://test"
    ) as c:
        r = await c.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 200
    events = await _events(small_pool_app)
    assert len(events) == 1
    assert events[0].input_tokens == 10


async def test_proxy_without_provider_key_returns_503(app, client, upstream_mock, monkeypatch):
    monkeypatch.delitem(app.state.provider_keys, "anthropic")
    token, _, _ = await _setup(app)
    seen = _counting(upstream_mock, httpx.Response(200, json=_message()))
    for body in (_body(), {**_body(), "stream": True}):
        r = await client.post(URL, json=body, headers={"x-api-key": token})
        assert r.status_code == 503
        assert r.json()["type"] == "error"
        assert r.json()["error"]["type"] == "api_error"
        assert (
            r.json()["error"]["message"] == "Zerolag has no key configured for provider 'anthropic'"
        )
        assert r.headers["x-should-retry"] == "false"
    # token, body and model checks still come first
    r = await client.post(URL, json=_body())
    assert r.status_code == 401
    r = await client.post(URL, json=_body(OPUS), headers={"x-api-key": token})
    assert r.status_code == 400
    assert seen == []
    assert await _events(app) == []


async def test_proxy_uses_configured_base_url(settings, upstream_mock):
    from zerolag.app import create_app

    application = create_app(
        settings,
        upstream=upstream_mock.client,
        provider_keys={"openai": "test-openai-key"},
        base_urls={"anthropic": "http://mock.local/"},
    )
    try:
        token, _, _ = await _setup(application)
        seen = []

        async def sse():
            yield b"event: message_stop\ndata: {}\n\n"

        def handler(request):
            seen.append(request)
            if json.loads(request.content).get("stream"):
                return httpx.Response(200, content=sse())
            return httpx.Response(200, json=_message())

        upstream_mock.handler = handler
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        ) as c:
            for body in (_body(), {**_body(), "stream": True}):
                await c.post(URL, json=body, headers={"x-api-key": token})
        assert [str(r.url) for r in seen] == ["http://mock.local/v1/messages"] * 2
        assert {r.url.host for r in seen} == {"mock.local"}
    finally:
        await application.state.engine.dispose()


async def test_proxy_read_timeout_after_send_records_estimate(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.ReadTimeout("slow"))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 502
    events = await _events(app)
    assert len(events) == 1
    assert events[0].estimated is True
    assert events[0].input_tokens == 1  # "hi" = 2 chars / 2
    assert events[0].cost_usd > 0


async def test_proxy_bound_cutoff_records_estimate(app, client, upstream_mock, monkeypatch):
    from zerolag.proxy import routes

    monkeypatch.setattr(routes, "UPSTREAM_BOUND_S", 0.1)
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
    assert events[0].cost_usd > 0


async def test_metered_response_has_cost_header(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(
        upstream_mock,
        httpx.Response(200, json=_message({"input_tokens": 1000, "output_tokens": 200})),
    )
    r = await client.post(URL, json=_body(SONNET), headers={"x-api-key": token})
    assert r.status_code == 200
    events = await _events(app)
    assert r.headers["x-zerolag-cost-usd"] == "0.004000" == str(events[0].cost_usd)


async def test_refusal_has_no_cost_header(app, client, upstream_mock):
    token, owner_id, token_id = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    await _seed_event(app, owner_id, token_id, "20.00")
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert r.status_code == 429
    assert "x-zerolag-cost-usd" not in r.headers


async def test_task_tokens_get_higher_model_rpm_limit(
    app, client, upstream_mock, monkeypatch, settings
):
    monkeypatch.setattr(settings, "task_rpm_limit", 3)
    monkeypatch.setattr(settings, "agent_rpm_limit", 2)
    async with app.state.sessionmaker() as s:
        user = User(email="t@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        task, _ = await issue_token(s, user.id, "agent", "t", "agt_t", long_running=True)
        await s.commit()
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    for _ in range(3):
        r = await client.post(URL, json=_body(), headers={"x-api-key": task})
        assert r.status_code == 200
    r = await client.post(URL, json=_body(), headers={"x-api-key": task})
    assert r.status_code == 429


async def test_default_limits_for_long_running_agents():
    from zerolag.config import Settings

    s = Settings(_env_file=None)
    assert (s.task_rpm_limit, s.task_tool_rpm_limit, s.agent_rpm_limit) == (300, 600, 60)


async def test_cost_header_only_on_200_responses(app, client, upstream_mock):
    token, _, _ = await _setup(app)
    _counting(upstream_mock, httpx.Response(200, json=_message()))
    r = await client.post(URL, json=_body(), headers={"x-api-key": token})
    assert "x-zerolag-cost-usd" in r.headers
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    for status in (400, 529):
        _counting(upstream_mock, httpx.Response(status, json=err))
        r = await client.post(URL, json=_body(), headers={"x-api-key": token})
        assert r.status_code == status
        assert "x-zerolag-cost-usd" not in r.headers
