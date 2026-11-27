import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from zerolag.builder.models import Project
from zerolag.proxy import tokens
from zerolag.runtime.models import AgentRuntime, slugify

PW = "correct-horse-battery"


def test_slugify_basic():
    assert slugify("Refund Agent!", set()) == "refund-agent"
    assert slugify("  Refund   Bot__v2 ", set()) == "refund-bot-v2"


def test_slugify_suffixes_when_taken():
    assert slugify("Refund Agent", {"refund-agent"}) == "refund-agent-2"
    assert slugify("Refund Agent", {"refund-agent", "refund-agent-2"}) == "refund-agent-3"


def test_slugify_max_40_chars_even_with_suffix():
    s = slugify("a" * 100, set())
    assert len(s) == 40
    t = slugify("a" * 100, {s})
    assert len(t) <= 40 and t.endswith("-2") and t not in {s}


def test_slugify_empty_falls_back():
    assert slugify("!!!", set()) == "agent"
    assert slugify("", {"agent"}) == "agent-2"


def test_slugify_no_trailing_hyphen_after_truncation():
    s = slugify("a" * 39 + " b", set())
    assert not s.endswith("-") and len(s) <= 40


async def test_agent_runtime_row_defaults_and_unique_project(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
        owner = r.json()["id"]
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="t", prompt="p")
        s.add(p)
        await s.flush()
        rt = AgentRuntime(project_id=p.id, owner_id=owner)
        s.add(rt)
        await s.commit()
        assert rt.id.startswith("agt_")
        assert rt.deployed_status == "none" and rt.slug is None
        s.add(AgentRuntime(project_id=p.id, owner_id=owner))
        with pytest.raises(IntegrityError):
            await s.flush()


async def test_agent_tokens_hidden_from_dev_list(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
        owner = r.json()["id"]
        async with app.state.sessionmaker() as s:
            _, row = await tokens.issue_token(s, owner, "agent", "a", agent_id="agt_x")
            await tokens.issue_token(s, owner, "dev", "mine")
            await s.commit()
            agent_token_id = row.id
        listed = (await c.get("/api/model-tokens")).json()
        assert [t["name"] for t in listed] == ["mine"]
        assert (await c.delete(f"/api/model-tokens/{agent_token_id}")).status_code == 404
