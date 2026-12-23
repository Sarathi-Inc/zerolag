"""Deploying agents: every agent is served inside Zerolag (the native router); the public
proxy at /agents/<slug>/… reaches it (REST, MCP over streamable HTTP, A2A). A task agent
deployed as a FakeTarget container is made with `container_tasks` (the deploy path from before
plan 2, still in the code until plan 3): the container records, startup and undeploy rules
that still apply to agents not moved yet, and that path's own failure handling."""

import asyncio
import copy
import json
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from sqlalchemy import select
from test_generate_runner import PRD, Upstream, package

from zerolag.agents import config as agent_config
from zerolag.agents import router as native_router
from zerolag.agents.scope import AgentScope
from zerolag.assistant.runtime import seal, unseal
from zerolag.builder.client import BASE_URL
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.config import Settings
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.runner import InProcessAgent
from zerolag.proxy.tokens import ModelToken, hash_token
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import (
    UNAVAILABLE_MESSAGE,
    FakeTarget,
    ImageMissing,
    RuntimeUnavailable,
    Unavailable,
)

PW = "correct-horse-battery"
PUBLIC = "http://localhost:8000/agents"
NAME = "zl-deployed-refund-helper"  # a task agent's container (deployed before plan 2)


@contextmanager
def task_containers():
    """Task agents deploy as containers in the block, as they did before plan 2."""
    before = agent_config.DEPLOYED_NATIVE
    agent_config.DEPLOYED_NATIVE = tuple(t for t in before if t != "task")
    try:
        yield
    finally:
        agent_config.DEPLOYED_NATIVE = before


@pytest.fixture
def container_tasks():
    """The whole test deploys task agents as containers (the pre-plan-2 path)."""
    with task_containers():
        yield


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Chat and io agents keep their key and model token sealed: Zerolag needs its key."""
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture(autouse=True)
async def _close_native(app):
    yield
    await native_router.shutdown(app)


def native_name(pid: str) -> str:
    return AgentScope(pid, "deployed").name()


def opened(app, sealed: str | None) -> str:
    return unseal(sealed, app.state.settings)


@pytest.fixture
async def agents(app, fake_target: FakeTarget):
    """A container (only a task agent has one now) is the rendered refund agent, in-process;
    its model calls go through this Zerolag app's gateway (answered by the upstream mock).
    Chat and io agents are served by the native router through the same gateway."""
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    files, _ = package()
    made: list[InProcessAgent] = []

    def factory(env: dict[str, str]) -> InProcessAgent:
        made.append(InProcessAgent(files, env, http_client=gateway))
        return made[-1]

    fake_target.app_factory = factory
    yield made
    await settle_all(app)  # deploys still building in the background
    for a in made:
        await a.aclose()
    await gateway.aclose()


@pytest.fixture(autouse=True)
async def _no_deploy_outlives_its_test(app):
    yield
    await settle_all(app)


async def settle_all(app) -> None:
    for pid in list(app.state.deploys):
        await deploy.settle(app, pid)


async def deploy_now(
    app, c: httpx.AsyncClient, pid: str, body: dict | None = None
) -> tuple[httpx.Response, dict]:
    """POST /deploy (it answers at once), let the background part finish, then read the
    deployment: (the POST's response, the settled deployment)."""
    r = await c.post(f"/api/projects/{pid}/deploy", json=body if body is not None else {})
    if r.status_code == 200:
        assert r.json()["status"] == "deploying", r.text
        await deploy.settle(app, pid)
    return r, (await c.get(f"/api/projects/{pid}/deployment")).json()


async def login(app) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": f"{uuid4().hex}@x.com", "password": PW})
    assert r.status_code == 201
    return c, (await c.get("/api/auth/me")).json()["id"]


async def ready_project(app, owner_id: str, status: str = "ready") -> tuple[str, str]:
    files, _ = package()
    data = PrdView.model_validate(copy.deepcopy(PRD)).model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=data["name"], prompt="A refund bot", status=status)
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        b = Build(project_id=p.id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        return p.id, b.id


async def runtime(app, project_id: str) -> AgentRuntime | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))


async def agent_tokens(app, owner_id: str) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(ModelToken)
            .where(ModelToken.owner_id == owner_id, ModelToken.purpose == "agent")
            .order_by(ModelToken.created_at)
        )
        return list(rows)


async def deployed(app, upstream_mock) -> tuple[httpx.AsyncClient, str, str, dict]:
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    assert shown["status"] == "running", shown
    return c, owner, pid, {**shown, "apiKey": r.json().get("apiKey")}


def public_client(app) -> httpx.AsyncClient:
    """A caller on the internet: no Zerolag session."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# --- deploy ---------------------------------------------------------------------------------


async def test_deploy_shows_the_key_once(app, upstream_mock, fake_target, agents):
    c, owner, pid, out = await deployed(app, upstream_mock)
    key = out["apiKey"]
    assert key.startswith("zla_") and len(key) > 40
    assert out["slug"] == "refund-helper"
    assert out["status"] == "running"
    base = f"{PUBLIC}/refund-helper"
    assert out["endpoints"] == {
        "rest": f"{base}/v1/runs",
        "mcp": f"{base}/mcp",
        "a2aCard": f"{base}/.well-known/agent-card.json",
        "a2a": f"{base}/a2a",
    }
    assert datetime.fromisoformat(out["deployedAt"]) <= datetime.now(UTC)

    # Served inside Zerolag: no image, no container.
    assert fake_target.containers == {} and fake_target.images == {}
    rt = await runtime(app, pid)
    assert rt is not None
    assert rt.owner_id == owner and rt.deployed_container == native_name(pid)
    [token] = await agent_tokens(app, owner)
    assert token.agent_id == rt.id and token.revoked_at is None
    assert token.token_hash == hash_token(opened(app, rt.agent_token_sealed))
    # The key is stored as its hash and sealed, never in the clear.
    assert rt.agent_key_hash == hash_token(key)
    assert opened(app, rt.agent_key_sealed) == key
    assert key not in json.dumps({k: str(v) for k, v in vars(rt).items()})
    # The agent runs the plan's model and knows its public address.
    async with public_client(app) as pub:
        card = (await pub.get("/agents/refund-helper/.well-known/agent-card.json")).json()
    assert card["url"] == f"{base}/a2a"

    again = await c.get(f"/api/projects/{pid}/deployment")
    assert again.status_code == 200
    shown = again.json()
    assert "apiKey" not in shown and key not in again.text
    assert {k: shown[k] for k in ("slug", "status", "endpoints", "deployedAt")} == {
        k: out[k] for k in ("slug", "status", "endpoints", "deployedAt")
    }
    await c.aclose()


async def test_deployment_before_any_deploy(app):
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r = await c.get(f"/api/projects/{pid}/deployment")
    assert r.json()["status"] == "none" and r.json()["slug"] is None
    await c.aclose()


async def test_rest_through_the_public_proxy(app, upstream_mock, agents):
    c, _, _, out = await deployed(app, upstream_mock)
    async with public_client(app) as pub:
        r = await pub.post(
            "/agents/refund-helper/v1/runs",
            json={"input": "I want my money back"},
            headers=bearer(out["apiKey"]),
        )
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "Sure, what's your order number?"
        rid = r.json()["run_id"]
        got = await pub.get(f"/agents/refund-helper/v1/runs/{rid}", headers=bearer(out["apiKey"]))
        assert got.status_code == 200 and got.json()["id"] == rid

        no_key = await pub.post("/agents/refund-helper/v1/runs", json={"input": "hi"})
        assert no_key.status_code == 401  # the agent's own answer
        assert "agent API key" in no_key.json()["detail"]
        wrong = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer("nope")
        )
        assert wrong.status_code == 401
    # Zerolag's own session is no key to the agent either.
    r = await c.post("/agents/refund-helper/v1/runs", json={"input": "hi"})
    assert r.status_code == 401
    await c.aclose()


@asynccontextmanager
async def mcp_through_zerolag(app, slug: str, key: str):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test", headers=bearer(key)
    )
    url = f"http://test/agents/{slug}/mcp"
    async with http, Client(streamable_http_client(url, http_client=http)) as client:
        yield client


async def test_mcp_through_the_public_proxy(app, upstream_mock, agents):
    c, _, _, out = await deployed(app, upstream_mock)
    async with mcp_through_zerolag(app, "refund-helper", out["apiKey"]) as mcp:
        tools = (await mcp.list_tools()).tools
        result = await mcp.call_tool("send_message", {"message": "I want my money back"})
    assert [t.name for t in tools] == ["send_message"]
    assert not result.is_error
    assert result.structured_content["reply"] == "Sure, what's your order number?"
    assert result.structured_content["conversation_id"].startswith("conv_")
    await c.aclose()


async def test_a2a_through_the_public_proxy(app, upstream_mock, agents):
    c, _, _, out = await deployed(app, upstream_mock)
    async with public_client(app) as pub:
        card = await pub.get("/agents/refund-helper/.well-known/agent-card.json")
        assert card.status_code == 200
        assert card.json()["url"] == f"{PUBLIC}/refund-helper/a2a"
        message = {"role": "user", "messageId": "m-1", "parts": [{"kind": "text", "text": "hi"}]}
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}
        r = await pub.post("/agents/refund-helper/a2a", json=rpc, headers=bearer(out["apiKey"]))
        assert r.status_code == 200, r.text
        assert "error" not in r.json()
        assert (await pub.post("/agents/refund-helper/a2a", json=rpc)).status_code == 401
    await c.aclose()


async def test_a2a_1_0_through_the_public_proxy(app, upstream_mock, agents):
    """A 1.0 client says so with `A2A-Version`; without it the SDK assumes 0.3 and refuses
    `SendMessage`, so the proxy must pass the header on."""
    c, _, _, out = await deployed(app, upstream_mock)
    message = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}}
    headers = {**bearer(out["apiKey"]), "A2A-Version": "1.0"}
    async with public_client(app) as pub:
        r = await pub.post("/agents/refund-helper/a2a", json=rpc, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "error" not in body, body
    reply = body["result"]["message"]
    assert reply["role"] == "ROLE_AGENT" and reply["parts"][0]["text"]
    await c.aclose()


async def test_redeploy_keeps_the_key_and_token(app, upstream_mock, fake_target, agents):
    c, owner, pid, out = await deployed(app, upstream_mock)
    first = await runtime(app, pid)
    [token] = await agent_tokens(app, owner)

    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    assert "apiKey" not in r.json() and shown["status"] == "running"
    second = await runtime(app, pid)
    assert second.deployed_container == native_name(pid) and fake_target.containers == {}
    assert second.deployed_at > first.deployed_at
    assert opened(app, second.agent_key_sealed) == out["apiKey"]
    assert opened(app, second.agent_token_sealed) == opened(app, first.agent_token_sealed)
    assert [t.id for t in await agent_tokens(app, owner)] == [token.id]
    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer(out["apiKey"])
        )
    assert ok.status_code == 200
    await c.aclose()


async def test_redeploy_when_the_sealed_keys_cant_be_read_makes_new_secrets(
    app, upstream_mock, fake_target, agents
):
    c, owner, pid, out = await deployed(app, upstream_mock)
    # ZEROLAG_SECRET_KEY changed: the sealed key and token can't be opened any more.
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    r, _ = await deploy_now(app, c, pid)
    assert r.status_code == 200
    new_key = r.json()["apiKey"]
    assert new_key != out["apiKey"]
    old, new = await agent_tokens(app, owner)
    assert old.revoked_at is not None and new.revoked_at is None
    rt = await runtime(app, pid)
    assert rt is not None and rt.agent_token_id == new.id
    assert rt.agent_key_hash == hash_token(new_key)
    assert opened(app, rt.agent_key_sealed) == new_key
    assert hash_token(opened(app, rt.agent_token_sealed)) == new.token_hash
    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer(new_key)
        )
    assert ok.status_code == 200, ok.text
    await c.aclose()


async def test_rotate_key(app, upstream_mock, agents):
    c, _, pid, out = await deployed(app, upstream_mock)
    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200, r.text
    assert shown["status"] == "running"
    new_key = r.json()["apiKey"]
    assert new_key != out["apiKey"] and new_key.startswith("zla_")
    assert (await runtime(app, pid)).agent_key_hash == hash_token(new_key)
    async with public_client(app) as pub:
        url = "/agents/refund-helper/v1/runs"
        old = await pub.post(url, json={"input": "hi"}, headers=bearer(out["apiKey"]))
        new = await pub.post(url, json={"input": "hi"}, headers=bearer(new_key))
    assert [old.status_code, new.status_code] == [401, 200]
    await c.aclose()


async def test_undeploy_stops_the_agent(app, upstream_mock, fake_target, agents):
    c, owner, pid, out = await deployed(app, upstream_mock)
    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "stopped" and r.json()["slug"] == "refund-helper"
    assert NAME not in fake_target.containers
    [token] = await agent_tokens(app, owner)
    assert token.revoked_at is not None
    rt = await runtime(app, pid)
    assert rt.deployed_container is None
    assert (rt.agent_key_hash, rt.agent_key_sealed, rt.agent_token_sealed) == (None, None, None)
    async with public_client(app) as pub:
        gone = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer(out["apiKey"])
        )
    assert gone.status_code == 404
    assert gone.json() == {"detail": "No agent is deployed at this address."}
    assert (await c.get(f"/api/projects/{pid}/deployment")).json()["status"] == "stopped"

    # Deploying again keeps the address and makes a new key.
    again, shown = await deploy_now(app, c, pid)
    assert again.status_code == 200 and shown["status"] == "running"
    assert again.json()["slug"] == "refund-helper" and again.json()["apiKey"] != out["apiKey"]
    await c.aclose()


async def test_double_deploy_is_409(app, upstream_mock, fake_target, agents, monkeypatch):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    release = asyncio.Event()
    entered = asyncio.Event()
    real_token = deploy._agent_token

    async def slow_token(s, plan):
        entered.set()
        await release.wait()
        return await real_token(s, plan)

    monkeypatch.setattr(deploy, "_agent_token", slow_token)
    # The first answers while it is still going live: with the key, `deploying`.
    first = await asyncio.wait_for(c.post(f"/api/projects/{pid}/deploy", json={}), 5)
    assert first.status_code == 200
    assert first.json()["status"] == "deploying" and first.json()["apiKey"].startswith("zla_")
    await asyncio.wait_for(entered.wait(), 5)
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert shown["status"] == "deploying" and "apiKey" not in shown
    second = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert second.status_code == 409
    assert second.json() == {"detail": "Zerolag is already deploying this agent."}
    stop = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert stop.status_code == 409
    release.set()
    await deploy.settle(app, pid)
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert shown["status"] == "running"
    assert len(await agent_tokens(app, owner)) == 1
    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs",
            json={"input": "hi"},
            headers=bearer(first.json()["apiKey"]),
        )
    assert ok.status_code == 200  # the key shown before the agent started is its key
    await c.aclose()


async def test_not_ready_is_409(app, agents):
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner, status="building")
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "Build and test the agent before deploying it."}
    await c.aclose()


async def test_no_docker_is_needed_for_any_agent(app, upstream_mock, agents):
    """Without Docker a task agent deploys inside Zerolag, as a chat agent does; only a move
    from a container (which needs it to read the container) is refused, before anything
    changes."""
    from test_runtime_preview import _ready_task_project

    Upstream(upstream_mock)
    app.state.target.inner = Unavailable()  # under the native wrapper
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running", shown
    assert (await runtime(app, pid)).deployed_container == native_name(pid)
    chat, _ = await ready_project(app, owner)
    r, shown = await deploy_now(app, c, chat)
    assert r.status_code == 200 and shown["status"] == "running", shown

    async with app.state.sessionmaker() as s:  # a task agent still in its container
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.deployed_container = "zl-deployed-refund-helper"
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503 and r.json() == {"detail": UNAVAILABLE_MESSAGE}
    assert (await runtime(app, pid)).deployed_status == "running"
    await c.aclose()


async def test_agent_that_never_gets_healthy_fails(app, fake_target, monkeypatch, container_tasks):
    from test_runtime_preview import _ready_task_project

    fake_target.app_factory = lambda env: None
    monkeypatch.setattr(deploy, "HEALTH_TIMEOUT_S", 0.2)
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200
    assert NAME not in fake_target.containers
    assert all(t.revoked_at is not None for t in await agent_tokens(app, owner))
    assert shown["status"] == "failed"
    assert shown["error"] == "Your agent didn't start — deploy again."
    async with public_client(app) as pub:
        r = await pub.get("/agents/refund-helper/v1/runs")
    assert r.status_code == 503
    assert r.json() == {"detail": "This agent isn't running right now."}
    await c.aclose()


async def test_another_user_gets_404(app, upstream_mock, fake_target, agents):
    c, _, pid, _ = await deployed(app, upstream_mock)
    before = (await runtime(app, pid)).deployed_at
    other, _ = await login(app)
    for method, path, body in [
        ("POST", "deploy", {}),
        ("POST", "deploy", {"rotateKey": True}),
        ("GET", "deployment", None),
        ("POST", "undeploy", {}),
    ]:
        r = await other.request(method, f"/api/projects/{pid}/{path}", json=body)
        assert r.status_code == 404, (method, path, r.status_code)
    rt = await runtime(app, pid)
    assert rt.deployed_at == before and rt.deployed_container == native_name(pid)
    assert rt.deployed_status == "running"
    await c.aclose()
    await other.aclose()


async def test_agent_tokens_are_hidden_from_the_dev_list(app, upstream_mock, agents):
    c, owner, _, _ = await deployed(app, upstream_mock)
    [token] = await agent_tokens(app, owner)
    listed = await c.get("/api/model-tokens")
    assert listed.status_code == 200 and listed.json() == []
    assert (await c.delete(f"/api/model-tokens/{token.id}")).status_code == 404
    await c.aclose()


async def test_names_that_collide_get_a_suffix(app, upstream_mock, agents):
    Upstream(upstream_mock)
    c, owner = await login(app)
    one, _ = await ready_project(app, owner)
    two, _ = await ready_project(app, owner)
    a, _ = await deploy_now(app, c, one)
    b, _ = await deploy_now(app, c, two)
    assert [a.json()["slug"], b.json()["slug"]] == ["refund-helper", "refund-helper-2"]
    await c.aclose()


async def test_a_slug_taken_concurrently_is_retried(app, upstream_mock, agents, monkeypatch):
    """Two first deploys pick the same free slug; the second one's commit hits the unique
    index and it moves to the next suffix."""
    Upstream(upstream_mock)
    c, owner = await login(app)
    one, _ = await ready_project(app, owner)
    two, _ = await ready_project(app, owner)
    assert (await c.post(f"/api/projects/{one}/deploy", json={})).status_code == 200
    real = deploy._taken_slugs
    calls = 0

    async def stale(s: Any) -> set[str]:
        nonlocal calls
        calls += 1
        return set() if calls == 1 else await real(s)  # the first look missed the winner

    monkeypatch.setattr(deploy, "_taken_slugs", stale)
    r = await c.post(f"/api/projects/{two}/deploy", json={})
    assert r.status_code == 200, r.text
    assert r.json()["slug"] == "refund-helper-2" and calls == 2
    await c.aclose()


# --- startup --------------------------------------------------------------------------------


async def test_startup_marks_vanished_agents_failed(app, upstream_mock, fake_target, task_stub):
    """A task agent whose container is gone is failed; a native agent has no container and
    stays running."""
    with task_containers():
        c, _, pid, _ = await task_deployed(app)  # "refund-helper"
        _, _, other_pid, _ = await task_deployed(app)  # "refund-helper-2"
    _, _, native_pid, _ = await deployed(app, upstream_mock)  # "refund-helper-3", no container
    kept = fake_target.containers[NAME].id
    del fake_target.containers["zl-deployed-refund-helper-2"]
    async with app.router.lifespan_context(app):
        assert fake_target.containers[NAME].id == kept  # left alone
        assert (await runtime(app, pid)).deployed_status == "running"
        gone = await runtime(app, other_pid)
        assert gone.deployed_status == "failed"
        assert gone.last_error == "The agent stopped — deploy again."
        native = await runtime(app, native_pid)
        assert native.deployed_status == "running" and native.last_error is None
    await c.aclose()


async def test_startup_settles_a_native_deploy_cut_short(app, upstream_mock, agents):
    c, _, pid, _ = await deployed(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.deployed_status = "deploying"  # the API stopped before the redeploy's last commit
        await s.commit()
    await deploy.startup(app)
    rt = await runtime(app, pid)
    assert rt.deployed_status == "running" and rt.deployed_container == native_name(pid)
    await c.aclose()


async def test_startup_without_docker_still_starts(app):
    app.state.target = Unavailable()
    async with app.router.lifespan_context(app):
        pass


# --- reading a container's env back (redeploy keeps the key) -------------------------------


async def test_local_docker_reads_env_of_managed_containers_only():
    from test_runtime_target import StubClient, StubContainer, local

    client = StubClient()
    mine = StubContainer("zl-deployed-a", {"zerolag.managed": "true"})
    mine.attrs = {"Config": {"Env": ["AGENT_API_KEY=k=with=equals", "PATH=/bin", "JUNK"]}}
    theirs = StubContainer("zl-deployed-b", {})
    theirs.attrs = {"Config": {"Env": ["AGENT_API_KEY=not-ours"]}}
    client.containers.items += [mine, theirs]
    docker = local(client)
    assert await docker.env("zl-deployed-a") == {"AGENT_API_KEY": "k=with=equals", "PATH": "/bin"}
    assert await docker.env("zl-deployed-b") is None  # not labelled: never read
    assert await docker.env("zl-deployed-c") is None
    with pytest.raises(RuntimeUnavailable):
        await Unavailable().env("x")


async def test_a_failed_redeploy_keeps_its_cause(app, fake_target, task_stub, container_tasks):
    from zerolag.runtime.target import BuildFailed

    c, _, pid, _ = await task_deployed(app)
    del fake_target.containers[NAME]
    app.state.agent_images.clear()

    async def broken(tag: str, files: dict[str, str]) -> str:
        raise BuildFailed("pip exploded")

    fake_target.build = broken
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200
    assert shown["status"] == "failed"
    assert shown["error"] == "Zerolag couldn't build your agent's image — try again."
    await c.aclose()


async def test_redeploy_of_a_new_build_keeps_the_previous_image(
    app, fake_target, task_stub, container_tasks
):
    c, owner, pid, _ = await task_deployed(app)
    old_image = fake_target.containers[NAME].image
    deployed_build = (await runtime(app, pid)).deployed_build_id
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        files = await s.scalars(select(BuildFile).where(BuildFile.build_id == deployed_build))
        s.add_all(BuildFile(build_id=b.id, path=f.path, content=f.content) for f in files)
        await s.commit()
        new_id = b.id
    r, _ = await deploy_now(app, c, pid)
    assert r.status_code == 200
    new_image = fake_target.containers[NAME].image
    assert new_image == f"zerolag-agent/refund-helper:{new_id}" != old_image
    assert {old_image, new_image} <= set(fake_target.images)  # kept for a manual rollback
    assert (await runtime(app, pid)).deployed_build_id == new_id
    await c.aclose()


async def test_shutdown_closes_the_proxy_client_even_if_preview_fails(app, monkeypatch):
    from zerolag.runtime import preview, proxy

    async def broken(app):
        raise RuntimeError("preview shutdown failed")

    monkeypatch.setattr(preview, "shutdown", broken)
    with pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            client = proxy._client(app)
    assert client.is_closed and app.state.proxy_http is None


async def test_a_key_without_the_prefix_is_kept_on_redeploy(
    app, upstream_mock, fake_target, agents
):
    """Deployments made before keys had the `zla_` prefix keep their key."""
    c, _, pid, _ = await deployed(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.agent_key_hash = hash_token("legacy-key-without-prefix")
        rt.agent_key_sealed = seal("legacy-key-without-prefix", app.state.settings)
        await s.commit()
    r, _ = await deploy_now(app, c, pid)
    assert r.status_code == 200 and "apiKey" not in r.json()
    rt = await runtime(app, pid)
    assert opened(app, rt.agent_key_sealed) == "legacy-key-without-prefix"
    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs",
            json={"input": "hi"},
            headers=bearer("legacy-key-without-prefix"),
        )
    assert ok.status_code == 200, ok.text
    await c.aclose()


async def test_builds_stop_on_shutdown_even_if_deploy_shutdown_fails(app, monkeypatch):
    import zerolag.app as app_module

    stopped: list[bool] = []

    async def broken(app):
        raise RuntimeError("deploy shutdown failed")

    async def stop_builds() -> None:
        stopped.append(True)

    monkeypatch.setattr(deploy, "shutdown", broken)
    monkeypatch.setattr(app_module, "stop_builds", stop_builds)
    with pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            pass
    assert stopped == [True]


# --- the background part of a deploy -------------------------------------------------------


async def test_a_first_deploy_that_fails_says_why(
    app, upstream_mock, fake_target, task_stub, container_tasks
):
    from test_runtime_preview import _ready_task_project

    from zerolag.runtime.target import BuildFailed

    async def broken(tag: str, files: dict[str, str]) -> str:
        raise BuildFailed("pip exploded")

    fake_target.build = broken
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and r.json()["apiKey"]
    assert shown["status"] == "failed"
    assert shown["error"] == "Zerolag couldn't build your agent's image — try again."
    assert all(t.revoked_at is not None for t in await agent_tokens(app, owner))
    async with public_client(app) as pub:
        r = await pub.get("/agents/refund-helper/v1/runs")
    assert r.status_code == 404  # nothing was ever started there
    await c.aclose()


async def test_a_redeploy_that_fails_early_keeps_the_agent_and_its_key(
    app, fake_target, task_stub, container_tasks
):
    """A rotation whose image build fails never replaced the container: the agent keeps
    serving with its old key, and the record says so (and why the redeploy failed)."""
    from zerolag.runtime.target import BuildFailed

    c, _, pid, _ = await task_deployed(app)
    key = fake_target.containers[NAME].env["AGENT_API_KEY"]
    first = fake_target.containers[NAME].id
    app.state.agent_images.clear()

    async def broken(tag: str, files: dict[str, str]) -> str:
        raise BuildFailed("pip exploded")

    fake_target.build = broken
    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200 and r.json()["apiKey"] != key
    assert shown["status"] == "running"
    assert shown["error"] == "Zerolag couldn't build your agent's image — try again."
    rt = await runtime(app, pid)
    assert rt.agent_key_hash == hash_token(key)
    assert opened(app, rt.agent_key_sealed) == key
    assert fake_target.containers[NAME].id == first
    await c.aclose()


async def test_a_native_redeploy_that_fails_keeps_the_agent_and_its_key(
    app, upstream_mock, agents, monkeypatch
):
    """A native redeploy changes the record only in its last commit: when it fails, the
    agent keeps serving with its old key, and the record says why."""
    c, owner, pid, out = await deployed(app, upstream_mock)
    before = await runtime(app, pid)

    async def broken(s, plan):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(deploy, "_agent_token", broken)
    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200 and r.json()["apiKey"] != out["apiKey"]
    assert shown["status"] == "running"
    assert shown["error"] == "The agent stopped — deploy again."
    rt = await runtime(app, pid)
    for column in ("agent_key_hash", "agent_key_sealed", "agent_token_sealed", "agent_token_id"):
        assert getattr(rt, column) == getattr(before, column), column
    assert len(await agent_tokens(app, owner)) == 1
    async with public_client(app) as pub:
        ok = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": "hi"}, headers=bearer(out["apiKey"])
        )
    assert ok.status_code == 200, ok.text
    await c.aclose()


async def test_a_vanished_image_is_built_again(app, fake_target, task_stub, container_tasks):
    c, _, pid, _ = await task_deployed(app)
    tag = fake_target.containers[NAME].image
    assert tag in app.state.agent_images
    real_run = fake_target.run

    async def image_gone(name, image, env, labels, role, **_):
        raise ImageMissing(image)

    fake_target.run = image_gone
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running"  # the previous container still serves
    assert "is missing" in shown["error"]
    assert tag not in app.state.agent_images  # not trusted any more
    builds: list[str] = []
    real_build = fake_target.build

    async def counting(t: str, files: dict[str, str]) -> str:
        builds.append(t)
        return await real_build(t, files)

    fake_target.build = counting
    fake_target.run = real_run
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running" and builds == [tag]
    await c.aclose()


async def test_undeploy_when_docker_errors_is_a_plain_503(
    app, fake_target, task_stub, container_tasks
):
    import docker.errors

    c, _, pid, _ = await task_deployed(app)

    async def broken(name: str) -> None:
        raise docker.errors.APIError("500 Server Error: driver failed")

    fake_target.remove = broken
    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 503
    assert r.json() == {"detail": "Zerolag couldn't stop your agent — try again."}
    await c.aclose()


async def test_startup_removes_deployed_containers_no_record_knows(
    app, upstream_mock, fake_target, task_stub
):
    with task_containers():
        c, _, pid, _ = await task_deployed(app)
    _, _, native_pid, _ = await deployed(app, upstream_mock)
    labels = {"zerolag.owner": "usr_x", "zerolag.project": "prj_x"}
    await fake_target.run("zl-deployed-orphan", "img", {}, labels, "deployed")
    await fake_target.run("zl-preview-other", "img", {}, labels, "preview")
    async with app.router.lifespan_context(app):
        assert "zl-deployed-orphan" not in fake_target.containers
        assert NAME in fake_target.containers  # its record keeps it
        assert (await runtime(app, pid)).deployed_status == "running"
        assert (await runtime(app, native_pid)).deployed_status == "running"
    await c.aclose()


async def test_startup_removes_nothing_when_the_records_cant_be_read(
    app, fake_target, task_stub, container_tasks
):
    c, _, _, _ = await task_deployed(app)
    real = app.state.sessionmaker

    def broken():
        raise RuntimeError("database down")

    app.state.sessionmaker = broken
    try:
        await deploy.startup(app)
    finally:
        app.state.sessionmaker = real
    assert NAME in fake_target.containers
    await c.aclose()


async def test_startup_marks_an_exited_agent_failed(app, fake_target, task_stub, container_tasks):
    c, _, pid, _ = await task_deployed(app)
    fake_target.containers[NAME].status = "exited"
    await deploy.startup(app)
    rt = await runtime(app, pid)
    assert rt.deployed_status == "failed"
    assert rt.last_error == "The agent stopped — deploy again."
    await c.aclose()


# --- long-running (`task`) agents: webhook secret, token flags ------------------------------

TASK_NAME = NAME


@pytest.fixture
def task_stub(fake_target: FakeTarget):
    """What a task container (made with `container_tasks`) answers."""
    from test_runtime_preview import StubTaskAgent

    agent = StubTaskAgent()
    fake_target.app_factory = lambda env: agent
    return agent


async def task_deployed(app) -> tuple[httpx.AsyncClient, str, str, httpx.Response]:
    from test_runtime_preview import _ready_task_project

    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    assert shown["status"] == "running", shown
    return c, owner, pid, r


def _secret_ok(secret: str) -> bool:
    import base64

    return secret.startswith("whsec_") and len(base64.b64decode(secret[6:], validate=True)) == 24


def sealed_secret(app, rt: AgentRuntime) -> str:
    return opened(app, rt.webhook_secret_sealed)


async def test_a_task_deploy_makes_a_webhook_secret_shown_once(app, fake_target, caplog):
    c, owner, pid, r = await task_deployed(app)
    secret = r.json()["webhookSecret"]
    assert _secret_ok(secret)
    assert fake_target.containers == {}  # inside Zerolag: sealed on the record instead
    rt = await runtime(app, pid)
    assert rt.deployed_container == native_name(pid)
    assert sealed_secret(app, rt) == secret and secret not in (rt.webhook_secret_sealed or "")
    again = await c.get(f"/api/projects/{pid}/deployment")
    assert "webhookSecret" not in again.json() and secret not in again.text
    [token] = await agent_tokens(app, owner)
    assert token.long_running is True and token.max_tool_calls == 40
    assert secret not in caplog.text
    await c.aclose()


async def test_a_task_redeploy_keeps_the_secret_key_and_token(app, fake_target):
    c, owner, pid, first = await task_deployed(app)
    before = await runtime(app, pid)
    again, shown = await deploy_now(app, c, pid)
    assert again.status_code == 200 and shown["status"] == "running"
    assert "webhookSecret" not in again.json() and "apiKey" not in again.json()
    rt = await runtime(app, pid)
    assert sealed_secret(app, rt) == first.json()["webhookSecret"]
    assert opened(app, rt.agent_key_sealed) == first.json()["apiKey"]
    assert opened(app, rt.agent_token_sealed) == opened(app, before.agent_token_sealed)
    assert rt.agent_token_id == before.agent_token_id
    assert len(await agent_tokens(app, owner)) == 1
    # A new key (rotateKey) leaves the secret alone.
    rotated, _ = await deploy_now(app, c, pid, {"rotateKey": True})
    assert "webhookSecret" not in rotated.json()
    assert sealed_secret(app, await runtime(app, pid)) == first.json()["webhookSecret"]
    await c.aclose()


async def test_rotate_the_webhook_secret(app, fake_target, caplog):
    c, _, pid, r = await task_deployed(app)
    old = r.json()["webhookSecret"]
    key = r.json()["apiKey"]
    rot = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert rot.status_code == 200, rot.text
    new = rot.json()["webhookSecret"]
    assert _secret_ok(new) and new != old
    assert "apiKey" not in rot.json() and rot.json()["status"] == "running"
    rt = await runtime(app, pid)  # in effect at once: nothing to settle
    assert sealed_secret(app, rt) == new
    assert opened(app, rt.agent_key_sealed) == key  # the key stays
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert shown["status"] == "running" and new not in json.dumps(shown)
    assert old not in caplog.text and new not in caplog.text
    await c.aclose()


async def test_rotate_keeps_the_deployed_build(app, fake_target):
    c, owner, pid, _ = await task_deployed(app)
    deployed_build = (await runtime(app, pid)).deployed_build_id
    async with app.state.sessionmaker() as s:  # a newer build, not deployed yet
        b = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        files = await s.scalars(select(BuildFile).where(BuildFile.build_id == deployed_build))
        s.add_all(BuildFile(build_id=b.id, path=f.path, content=f.content) for f in files)
        await s.commit()
    rot = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert rot.status_code == 200, rot.text
    await deploy.settle(app, pid)
    assert (await runtime(app, pid)).deployed_build_id == deployed_build
    await c.aclose()


async def test_rotating_a_task_containers_secret_moves_it(app, fake_target, task_stub):
    """A task agent not moved yet gets its new secret with the move (a deploy of the build it
    runs): nothing in its container to rotate in place."""
    with task_containers():
        c, _, pid, r = await task_deployed(app)
    old = r.json()["webhookSecret"]
    fake_target.files[TASK_NAME] = {"/agent/data/tasks.db": _empty_tasks_db()}
    rot = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert rot.status_code == 200, rot.text
    new = rot.json()["webhookSecret"]
    assert _secret_ok(new) and new != old
    await deploy.settle(app, pid)
    rt = await runtime(app, pid)
    assert rt.deployed_container == native_name(pid) and sealed_secret(app, rt) == new
    await c.aclose()


def _empty_tasks_db() -> bytes:
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "tasks.db"
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE tasks (seq INTEGER PRIMARY KEY, id TEXT, status TEXT)")
        db.commit()
        db.close()
        return path.read_bytes()


async def test_rotate_needs_a_running_task_agent(app, upstream_mock, agents, fake_target):
    c, _, pid, out = await deployed(app, upstream_mock)  # a chat agent
    r = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "Only long-running agents have a webhook secret."
    assert (await runtime(app, pid)).webhook_secret_sealed is None
    assert "webhookSecret" not in out
    other, _ = await login(app)
    assert (
        await other.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    ).status_code == 404
    await other.aclose()
    await c.aclose()


async def test_rotate_needs_a_deployment(app, task_stub):
    from test_runtime_preview import _ready_task_project

    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "Deploy the agent before rotating its webhook secret."
    await c.aclose()


async def test_a_task_container_lost_gets_a_new_secret(app, fake_target, task_stub):
    with task_containers():
        c, _, pid, r = await task_deployed(app)
    old = r.json()["webhookSecret"]
    del fake_target.containers[TASK_NAME]  # its volume holds no tasks file
    again, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    new = again.json()["webhookSecret"]
    assert _secret_ok(new) and new != old
    assert sealed_secret(app, await runtime(app, pid)) == new
    await c.aclose()


async def _two_ready_versions(app, owner: str, pid: str, first: str) -> tuple[str, str]:
    """Make the project's ready build v1 and a second ready build v2: (v1 build, v2 build)."""
    from zerolag.versions import store

    files, _ = package()
    async with app.state.sessionmaker() as s:
        b1 = await s.get(Build, first)
        await store.add_version(s, b1, "plan", app.state.settings)
        b2 = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b2)
        await s.flush()
        s.add_all(BuildFile(build_id=b2.id, path=k, content=v) for k, v in files.items())
        await store.add_version(s, b2, "plan", app.state.settings)
        await s.commit()
        return first, b2.id


async def test_revert_redeploys_the_chosen_build_end_to_end(
    app, upstream_mock, fake_target, agents
):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    v1_build, v2_build = await _two_ready_versions(app, owner, pid, first)
    _r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running" and shown["version"] == 2
    assert (await runtime(app, pid)).deployed_build_id == v2_build

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    await settle_all(app)
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == v1_build and rt.deployed_container == native_name(pid)
    assert rt.deployed_status == "running" and fake_target.containers == {}
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert (body["current"], body["live"]) == (1, 1)
    assert (await c.get(f"/api/projects/{pid}/deployment")).json()["version"] == 1
    await c.aclose()


async def test_build_to_deploy_refuses_a_foreign_or_unready_build(app):
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    _other, foreign = await ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        failed = Build(project_id=pid, owner_id=owner, prd_version=1, status="build_failed")
        s.add(failed)
        await s.commit()
        project = await s.get(Project, pid)
        assert (await deploy._build_to_deploy(s, project, False, first)).id == first
        for bad in (foreign, failed.id, "bld_missing"):
            with pytest.raises(deploy._NotReady):
                await deploy._build_to_deploy(s, project, False, bad)
    await c.aclose()


async def test_rotate_key_restarts_the_running_build_not_a_waiting_change(
    app, upstream_mock, fake_target, agents
):
    c, owner, pid, out = await deployed(app, upstream_mock)
    running = (await runtime(app, pid)).deployed_build_id
    files, _ = package()
    async with app.state.sessionmaker() as s:  # a change built and current, not deployed yet
        b = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        waiting = b.id
    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200, r.text
    assert shown["status"] == "running"
    assert r.json()["apiKey"] != out["apiKey"]
    assert (await runtime(app, pid)).deployed_build_id == running != waiting
    r, _ = await deploy_now(app, c, pid)  # a plain deploy still puts the change live
    assert (await runtime(app, pid)).deployed_build_id == waiting
    await c.aclose()
