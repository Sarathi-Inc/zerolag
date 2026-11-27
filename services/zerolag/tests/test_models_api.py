import httpx

PW = "correct-horse-battery"
ENABLED = {
    "anthropic/claude-haiku-5-5",
    "anthropic/claude-sonnet-5-5",
    "openai/gpt-6-luna",
    "openai/gpt-6.1-terra",
    "openai/gpt-6.2-sol",
}


async def test_models_api_lists_availability(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (
            await c.post("/api/auth/signup", json={"email": "m@example.com", "password": PW})
        ).status_code == 201
        r = await c.get("/api/models")
    assert r.status_code == 200
    body = r.json()
    assert [m["id"] for m in body] == [m.id for m in app.state.catalog.models]
    assert {m["id"] for m in body if m["available"]} == ENABLED
    assert set(body[0]) == {
        "id", "label", "provider", "tier", "enabled", "available", "supports_tools",
        "supports_vision", "context", "input_per_mtok", "output_per_mtok",
    }  # fmt: skip
    assert "key" not in r.text.lower()
    luna = next(m for m in body if m["id"] == "openai/gpt-6-luna")
    assert luna["input_per_mtok"] == "0.10"
    assert luna["output_per_mtok"] == "0.50"


async def test_models_api_requires_login(client):
    assert (await client.get("/api/models")).status_code == 401
