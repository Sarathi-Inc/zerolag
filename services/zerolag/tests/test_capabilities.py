from zerolag.builder.capabilities import Capabilities, capabilities, capability_text

NOT_YET = [
    ("Tools and web search", "Level 2"),
    ("Long-running tasks", "Level 3"),
    ("Documents and knowledge", "Level 4"),
    ("App integrations (Gmail, Slack…), schedules and approvals", "Level 5"),
    ("Memory across conversations", "Level 6"),
    ("Learning from feedback", "Level 7"),
    ("Teams of agents", "Level 8"),
    ("Finding new skills on its own", "Level 9"),
    ("Voice agents", "a later release"),
]
LABELS = [
    "Claude Haiku 5.5",
    "Claude Sonnet 5.5",
    "GPT-6 Luna",
    "GPT-6.1 Terra",
    "GPT-6.2 Sol",
]


def test_capabilities_models_are_routable(app):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.models == LABELS


def test_capabilities_models_follow_keys(app):
    c = capabilities(app.state.catalog, {"anthropic": "k"})
    assert c.models == ["Claude Haiku 5.5", "Claude Sonnet 5.5"]


async def test_capabilities_endpoint_public(client):
    r = await client.get("/api/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert body["not_yet"] == [{"feature": f, "level": lv} for f, lv in NOT_YET]
    assert body["models"] == LABELS


def test_capability_text_mentions_every_not_yet_item(app):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    text = capability_text(c)
    assert text.index("I can build:") < text.index("Not yet:")
    for f, lv in NOT_YET:
        assert f"{f} ({lv})" in text
    assert isinstance(c, Capabilities)
