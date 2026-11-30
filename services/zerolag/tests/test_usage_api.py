import httpx

PW = "correct horse battery"
URL = "/proxy/anthropic/v1/messages"
HAIKU = "claude-haiku-5-5"


async def _signup(app, email: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def test_usage_today_reports_own_spend_only(app, upstream_mock):
    # 8000 output tokens of Haiku at $0.50/M = $0.004
    upstream_mock.handler = lambda request: httpx.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": HAIKU,
            "content": [{"type": "text", "text": "hi"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 8000},
        },
    )
    a = await _signup(app, "a@example.com")
    b = await _signup(app, "b@example.com")
    token = (await a.post("/api/model-tokens", json={"name": "t"})).json()["token"]
    r = await a.post(
        URL,
        headers={"x-api-key": token, "anthropic-version": "2023-06-01"},
        json={"model": HAIKU, "max_tokens": 10, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 200

    ua = (await a.get("/api/usage/today")).json()
    assert ua["spent_usd"] == "0.004000"
    assert ua["cap_usd"] == "20.00"
    assert ua["remaining_usd"] == "19.996000"
    assert ua["resets_at"].endswith("T00:00:00Z")

    ub = (await b.get("/api/usage/today")).json()
    assert ub["spent_usd"] == "0.000000"
    assert ub["remaining_usd"] == "20.000000"
    await a.aclose()
    await b.aclose()


async def test_usage_today_has_agent_fields(app):
    c = await _signup(app, "a@example.com")
    j = (await c.get("/api/usage/today")).json()
    assert j["agent_cap_usd"] == "12.00"
    assert j["agent_spent_usd"] == "0.000000"
    await c.aclose()
