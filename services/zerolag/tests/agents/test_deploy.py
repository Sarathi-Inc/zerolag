"""Deploying a chat or io agent: no image, container or health wait. The record points at the
native deployed scope, the key and the agent's model token are sealed, and the router serves
it at the same public address. Task agents keep their container."""

# ruff: noqa: F401

import asyncio

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_generate_runner import Upstream
from test_runtime_deploy import (
    _two_ready_versions,
    agent_tokens,
    bearer,
    deploy_now,
    login,
    ready_project,
    runtime,
    settle_all,
)

from agents.native_helpers import _close_native, public_client, settings
from zerolag.agents.scope import AgentScope
from zerolag.assistant.runtime import unseal
from zerolag.autonomy.models import DeployEvent
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import deploy
from zerolag.runtime.target import FakeTarget

NO_SECRET = {"detail": "Agents need ZEROLAG_SECRET_KEY set."}
ASK = {"input": "I want my money back"}


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


@pytest.fixture
def no_containers(fake_target: FakeTarget, monkeypatch):
    """Any image build or container start fails the test."""

    async def refuse(*args, **kwargs):
        raise AssertionError("a chat or io deploy built an image or started a container")

    monkeypatch.setattr(fake_target, "build", refuse)
    monkeypatch.setattr(fake_target, "run", refuse)


async def test_native_deploy_is_instant(app, upstream_mock, fake_target, no_containers):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, build_id = await ready_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    key = r.json()["apiKey"]
    assert key.startswith("zla_")
    assert shown["status"] == "running" and shown["error"] is None
    assert shown["slug"] == "refund-helper"
    assert fake_target.containers == {}

    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.deployed_build_id == build_id and rt.deployed_at is not None
    assert rt.agent_key_hash == hash_token(key)
    assert unseal(rt.agent_key_sealed, app.state.settings) == key
    [token] = await agent_tokens(app, owner)
    assert rt.agent_token_id == token.id and token.revoked_at is None
    assert token.agent_id == rt.id
    assert hash_token(unseal(rt.agent_token_sealed, app.state.settings)) == token.token_hash

    async with public_client(app) as pub:
        ok = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
        wrong = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer("x"))
    assert ok.status_code == 200, ok.text
    assert ok.json()["output"] == "Sure, what's your order number?"
    assert wrong.status_code == 401
    await c.aclose()


async def test_deploy_refused_without_secret_key(app, fake_target, no_containers):
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503 and r.json() == NO_SECRET
    assert await runtime(app, pid) is None  # nothing changed: no slug, no record
    assert await agent_tokens(app, owner) == []
    await c.aclose()


async def test_redeploy_keeps_key_and_token(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    first, _ = await deploy_now(app, c, pid)
    key = first.json()["apiKey"]
    [token] = await agent_tokens(app, owner)
    sealed = (await runtime(app, pid)).agent_token_sealed

    again, shown = await deploy_now(app, c, pid)
    assert again.status_code == 200, again.text
    assert "apiKey" not in again.json() and shown["status"] == "running"
    assert [t.id for t in await agent_tokens(app, owner)] == [token.id]  # tools unchanged
    rt = await runtime(app, pid)
    assert rt.agent_token_id == token.id and rt.agent_key_hash == hash_token(key)
    assert unseal(rt.agent_token_sealed, app.state.settings) == unseal(sealed, app.state.settings)
    async with public_client(app) as pub:
        ok = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
    assert ok.status_code == 200, ok.text

    rotated, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    new_key = rotated.json()["apiKey"]
    assert new_key != key and shown["status"] == "running"
    async with public_client(app) as pub:
        old = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
        new = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(new_key))
    assert [old.status_code, new.status_code] == [401, 200]
    await c.aclose()


async def test_release_and_revert_redeploy_natively(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    v1, v2 = await _two_ready_versions(app, owner, pid, first)
    r, shown = await deploy_now(app, c, pid)
    key = r.json()["apiKey"]
    assert shown["version"] == 2

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    await settle_all(app)
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == v1 and rt.deployed_status == "running"
    assert rt.deployed_container == AgentScope(pid, "deployed").name()

    _row, made_key, _ = await deploy._start_deploy(app, pid, False, build_id=v2, actor="agent")
    assert made_key is None
    await settle_all(app)
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == v2 and rt.deployed_status == "running"
    async with app.state.sessionmaker() as s:
        events = list(
            await s.scalars(
                select(DeployEvent)
                .where(DeployEvent.project_id == pid)
                .order_by(DeployEvent.at, DeployEvent.id)
            )
        )
    assert [(e.version_number, e.actor) for e in events][-2:] == [(1, "owner"), (2, "agent")]
    async with public_client(app) as pub:
        ok = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
    assert ok.status_code == 200, ok.text
    await c.aclose()


async def test_task_deploy_still_uses_a_container(app, fake_target):
    from test_runtime_preview import StubTaskAgent, _ready_task_project

    fake_target.app_factory = lambda env: StubTaskAgent()
    # A task agent needs no secret key: its container holds its keys, as before.
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await login(app)
    pid, build_id = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    assert shown["status"] == "running"
    container = fake_target.containers["zl-deployed-refund-helper"]
    assert container.labels["zerolag.template"] == "task"
    assert container.volumes == {"zl-data-refund-helper": "/agent/data"}
    rt = await runtime(app, pid)
    assert rt.deployed_container == "zl-deployed-refund-helper"
    assert rt.deployed_build_id == build_id
    assert rt.agent_token_sealed is None
    await c.aclose()


async def _held_finish(monkeypatch) -> tuple:
    """`_finish_native` waits for `go` before switching: (entered, go)."""
    entered, go = asyncio.Event(), asyncio.Event()
    real = deploy._finish_native

    async def held(app, plan):
        entered.set()
        await go.wait()
        await real(app, plan)

    monkeypatch.setattr(deploy, "_finish_native", held)
    return entered, go


@pytest.fixture
async def hold(monkeypatch):
    """`hold()` holds `_finish_native` from then on; it is always let go when the test ends
    (pass or fail)."""
    made: list = []

    async def arm() -> tuple:
        made.append(await _held_finish(monkeypatch))
        return made[-1]

    yield arm
    for _entered, go in made:
        go.set()


async def test_redeploy_window_keeps_serving_the_old_build(app, upstream_mock, no_containers, hold):
    """While a native redeploy is `deploying`, the agent still answers, on the build it served,
    until the switch commits (a container kept serving too)."""
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    v1, v2 = await _two_ready_versions(app, owner, pid, first)
    r, _ = await deploy_now(app, c, pid)
    key = r.json()["apiKey"]
    served = (await runtime(app, pid)).deployed_build_id
    assert served == v2
    entered, go = await hold()
    await deploy._start_deploy(app, pid, False, build_id=v1, actor="owner")  # as a revert does
    await asyncio.wait_for(entered.wait(), 10)
    rt = await runtime(app, pid)
    assert rt.deployed_status == "deploying" and rt.deployed_build_id == served
    async with public_client(app) as pub:
        during = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
    assert during.status_code == 200, during.text
    assert [k[1] for k in app.state.native_apps] == [served]
    go.set()
    await deploy.settle(app, pid)
    rt = await runtime(app, pid)
    assert rt.deployed_status == "running" and rt.deployed_build_id == v1
    await c.aclose()


async def test_first_deploy_and_redeploy_after_undeploy_404_while_deploying(
    app, upstream_mock, no_containers, hold
):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await ready_project(app, owner)
    entered, go = await hold()
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    key = r.json()["apiKey"]
    await asyncio.wait_for(entered.wait(), 10)
    async with public_client(app) as pub:
        first = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
    assert first.status_code == 404, first.text
    go.set()
    await deploy.settle(app, pid)
    assert (await c.post(f"/api/projects/{pid}/undeploy", json={})).status_code == 200
    entered.clear()
    go.clear()
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    key = r.json()["apiKey"]
    await asyncio.wait_for(entered.wait(), 10)
    async with public_client(app) as pub:
        again = await pub.post("/agents/refund-helper/v1/runs", json=ASK, headers=bearer(key))
    assert again.status_code == 404, again.text
    go.set()
    await deploy.settle(app, pid)
    await c.aclose()
