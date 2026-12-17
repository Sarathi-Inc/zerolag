from zerolag.builder.capabilities import Capabilities, capabilities, capability_text

NOT_YET = [
    ("Organisations, departments and sharing", "Level 10"),
    ("Teams with agents outside Zerolag", "a later release"),
    ("Finding new skills on its own", "a later release"),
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


TOOLS_LINE = (
    "Agents that search the web, read pages, fetch public data, calculate and know the date"
)


async def test_tools_moved_from_not_yet_to_can_build(app, client):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.tools == TOOLS_LINE
    assert all("Tools" not in n.feature for n in c.not_yet)
    text = capability_text(c)
    assert f"- {TOOLS_LINE}" in text
    assert text.index(TOOLS_LINE) < text.index("Not yet:")
    assert "Tools and web search" not in text
    body = (await client.get("/api/capabilities")).json()
    assert body["tools"] == TOOLS_LINE


def test_can_build_mentions_long_running_tasks(app):
    text = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    assert "long research and batch tasks, up to 4 hours, with progress, stop and webhooks" in text
    assert "Long-running tasks" not in text
    for left in ("schedule", "approval", "browser", "Memory", "Teams"):
        assert left in text


KNOWLEDGE_LINE = (
    "Agents that answer from your documents and your company's knowledge, with page citations."
)


async def test_knowledge_moved_from_not_yet_to_can_build(app, client):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.knowledge == KNOWLEDGE_LINE
    assert all("Documents" not in n.feature for n in c.not_yet)
    text = capability_text(c)
    assert f"- {KNOWLEDGE_LINE}" in text
    assert text.index(KNOWLEDGE_LINE) < text.index("Not yet:")
    assert "Documents and knowledge" not in text
    body = (await client.get("/api/capabilities")).json()
    assert body["knowledge"] == KNOWLEDGE_LINE
    assert all(n["feature"] != "Documents and knowledge" for n in body["not_yet"])


MEMORY_LINE = (
    "Memory: chat agents remember each of their users across conversations (you choose what "
    "and for how long, and can delete a user's data); AI employees and Delegate remember you."
)


async def test_memory_moved_from_not_yet_to_can_build(app, client):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.memory == MEMORY_LINE
    assert all("Memory" not in n.feature for n in c.not_yet)
    text = capability_text(c)
    assert f"- {MEMORY_LINE}" in text
    assert text.index(MEMORY_LINE) < text.index("Not yet:")
    assert "Memory across conversations" not in text
    body = (await client.get("/api/capabilities")).json()
    assert body["memory"] == MEMORY_LINE


LEARNING_LINE = (
    "Learn from feedback (chat agents, io agents and AI employees): propose improved "
    "instructions from ratings and test them against saved cases"
)


async def test_learning_moved_from_not_yet_to_can_build(app, client):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.learning == LEARNING_LINE
    assert all("Learning" not in n.feature for n in c.not_yet)
    text = capability_text(c)
    assert f"- {LEARNING_LINE}" in text
    assert text.index(LEARNING_LINE) < text.index("Not yet:")
    assert "Learning from feedback (Level 7)" not in text
    body = (await client.get("/api/capabilities")).json()
    assert body["learning"] == LEARNING_LINE


async def test_self_evolving_moved_from_not_yet_to_can_build(app, client):
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert all("Improving" not in n.feature for n in c.not_yet)
    assert all(n.level != "Level 8" for n in c.not_yet)
    text = capability_text(c)
    assert f"- {c.self_evolving}" in text
    assert text.index(c.self_evolving) < text.index("Not yet:")
    body = (await client.get("/api/capabilities")).json()
    assert body["self_evolving"] == c.self_evolving
