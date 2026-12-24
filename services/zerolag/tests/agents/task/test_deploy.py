"""Deploying a task agent inside Zerolag: no image, container or health wait. The record
points at the native deployed scope; the key, the agent's model token and its webhook secret
are sealed (the secret is shown once and kept across redeploys; rotating it takes effect at
once, nothing restarts). A task agent deployed as a container before moves on its next
redeploy: new tasks are refused there (503, the template's draining sentence), its running
tasks get up to `MOVE_WAIT_S` to end, then its `tasks.db` and webhook secret are copied and
the agent switches; tasks still running end `interrupted` and their webhook, signed with the
same secret, is sent once from inside Zerolag (Review Focus 4). A move that fails leaves the
container serving."""

# ruff: noqa: F401

import asyncio
import json
import logging
import time

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_runtime_deploy import agent_tokens, bearer, deploy_now, login, runtime, settle_all
from test_runtime_preview import _ready_task_project

from agents.native_helpers import _close_native, public_client
from agents.task.legacy_tasks import (
    HOOK,
    NAME,
    SECRET,
    TASKS_DB,
    VOLUME,
    legacy_task_agent,
    native_store,
    put_db,
    template_tasks,
)
from zerolag.agents import legacy
from zerolag.agents import router as native_router
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import durable, messages, webhooks, workflows
from zerolag.assistant.runtime import seal, unseal
from zerolag.proxy.tokens import ModelToken, hash_token
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import FakeTarget

PUBLIC = "93.184.216.34"
MOVE_FAILED = "This agent's history couldn't be moved yet. Try again later."
DRAINING = {"detail": "This agent is restarting. Try again in a minute."}
BAD_SECRETS = ("whsec_", "plain secret", "whsec_not base64!", "whsec_#$%^")


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


@pytest.fixture
def no_containers(fake_target: FakeTarget, monkeypatch):
    async def refuse(*args, **kwargs):
        raise AssertionError("a task deploy built an image or started a container")

    monkeypatch.setattr(fake_target, "build", refuse)
    monkeypatch.setattr(fake_target, "run", refuse)


@pytest.fixture
def quick_move(monkeypatch):
    """A move waits at most `wait` seconds for the container's tasks, checking often."""

    def go(wait: float = 0.3) -> None:
        monkeypatch.setattr(deploy, "MOVE_WAIT_S", wait)
        monkeypatch.setattr(deploy, "MOVE_POLL_S", 0.05)

    go()
    return go


@pytest.fixture
def hooks(monkeypatch):
    """Webhooks go to a fake receiver (every request kept) through a fake public DNS."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async def sleeper(seconds):
        pass

    monkeypatch.setattr(durable, "sleeper", sleeper)
    monkeypatch.setattr(
        workflows,
        "webhook_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False),
    )
    monkeypatch.setattr(workflows, "webhook_resolver", lambda host: [PUBLIC])
    return seen


def _secret_ok(secret: str) -> bool:
    return deploy._webhook_secret_ok(secret)


def sealed_secret(app, rt: AgentRuntime) -> str:
    return unseal(rt.webhook_secret_sealed, app.state.settings)


async def _until(check, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


# --- a task agent's own deploys -------------------------------------------------------------


async def test_task_deploy_is_native_and_instant(app, running, fake_target, no_containers):
    c, owner = await login(app)
    pid, build_id = await _ready_task_project(app, owner)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    key, secret = r.json()["apiKey"], r.json()["webhookSecret"]
    assert key.startswith("zla_") and _secret_ok(secret)
    assert shown["status"] == "running" and shown["error"] is None
    assert fake_target.containers == {} and fake_target.images == {}

    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.deployed_build_id == build_id and rt.legacy_copied_at is not None
    assert unseal(rt.agent_key_sealed, app.state.settings) == key
    assert sealed_secret(app, rt) == secret
    # The model token is always there: a task without one would fail at its first model call.
    [token] = await agent_tokens(app, owner)
    assert rt.agent_token_id == token.id and token.revoked_at is None
    assert token.long_running is True and token.max_tool_calls == 40
    assert hash_token(unseal(rt.agent_token_sealed, app.state.settings)) == token.token_hash

    async with public_client(app) as pub:
        ok = await pub.get("/agents/refund-helper/v1/tasks", headers=bearer(key))
        wrong = await pub.get("/agents/refund-helper/v1/tasks", headers=bearer("x"))
        runs = await pub.post("/agents/refund-helper/v1/runs", json={}, headers=bearer(key))
    assert ok.status_code == 200, ok.text
    assert ok.json()["tasks"] == []
    assert wrong.status_code == 401
    assert runs.status_code == 400 and runs.json()["detail"] == messages.USE_TASKS
    await c.aclose()


async def test_a_task_agent_needs_the_secret_key(app, fake_target, no_containers):
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503 and r.json() == {"detail": "Agents need ZEROLAG_SECRET_KEY set."}
    assert await runtime(app, pid) is None
    await c.aclose()


async def test_webhook_secret_sealed_and_kept_on_redeploy(app, fake_target, no_containers, caplog):
    caplog.set_level(logging.DEBUG)
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    first, _ = await deploy_now(app, c, pid)
    secret, key = first.json()["webhookSecret"], first.json()["apiKey"]
    [token] = await agent_tokens(app, owner)

    again, shown = await deploy_now(app, c, pid)
    assert again.status_code == 200 and shown["status"] == "running"
    assert "webhookSecret" not in again.json() and "apiKey" not in again.json()
    assert "webhookSecret" not in shown and secret not in json.dumps(shown)
    rt = await runtime(app, pid)
    assert sealed_secret(app, rt) == secret and rt.webhook_secret_sealed != secret
    assert [t.id for t in await agent_tokens(app, owner)] == [token.id]

    rotated, _ = await deploy_now(app, c, pid, {"rotateKey": True})
    assert rotated.json()["apiKey"] != key and "webhookSecret" not in rotated.json()
    assert sealed_secret(app, await runtime(app, pid)) == secret
    assert secret not in caplog.text
    await c.aclose()


async def test_malformed_webhook_secret_is_replaced_on_deploy(app, fake_target, no_containers):
    """The template refused a malformed WEBHOOK_SECRET at startup; inside Zerolag the deploy
    never keeps one: a stored secret that isn't `whsec_` + 24 bytes, or won't open, is
    replaced by a new one (shown once)."""
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    await deploy_now(app, c, pid)
    other_key = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    for bad in (*(seal(b, app.state.settings) for b in BAD_SECRETS), seal(SECRET, other_key)):
        async with app.state.sessionmaker() as s:
            rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
            rt.webhook_secret_sealed = bad
            await s.commit()
        r, shown = await deploy_now(app, c, pid)
        assert r.status_code == 200 and shown["status"] == "running", shown
        new = r.json()["webhookSecret"]
        assert _secret_ok(new)
        assert sealed_secret(app, await runtime(app, pid)) == new
    await c.aclose()


async def test_rotate_secret_takes_effect_without_restart(app, running, fake_target, caplog):
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    first, _ = await deploy_now(app, c, pid)
    old, key = first.json()["webhookSecret"], first.json()["apiKey"]
    async with public_client(app) as pub:  # the router opens the agent's app
        assert (await pub.get("/agents/refund-helper/v1/tasks", headers=bearer(key))).is_success
    name = AgentScope(pid, "deployed").name()
    before = [e for k, e in app.state.native_apps.items() if k[0] == name]
    rt_before = await runtime(app, pid)

    rot = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert rot.status_code == 200, rot.text
    new = rot.json()["webhookSecret"]
    assert _secret_ok(new) and new != old and "apiKey" not in rot.json()
    # Nothing restarted: no deploy in flight, the same record and the same agent app.
    assert pid not in app.state.deploys and rot.json()["status"] == "running"
    rt = await runtime(app, pid)
    assert rt.deployed_at == rt_before.deployed_at and rt.deployed_status == "running"
    assert rt.agent_token_sealed == rt_before.agent_token_sealed
    assert [e for k, e in app.state.native_apps.items() if k[0] == name] == before
    assert sealed_secret(app, rt) == new
    # The next delivery signs with it.
    store = native_store(app, pid)
    task, _ = await store.create("q", None, None, {}, HOOK, None, {"shape": "research"})
    assert (await durable.delivery_ctx(app, task.id)).webhook_secret == new
    shown = (await c.get(f"/api/projects/{pid}/deployment")).json()
    assert new not in json.dumps(shown) and old not in caplog.text and new not in caplog.text
    await c.aclose()


async def test_rotate_needs_a_running_task_agent(app, fake_target):
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "Deploy the agent before rotating its webhook secret."
    await deploy_now(app, c, pid)
    await c.post(f"/api/projects/{pid}/undeploy", json={})
    r = await c.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    assert r.status_code == 409
    other, _ = await login(app)
    assert (
        await other.post(f"/api/projects/{pid}/deployment/webhook-secret", json={})
    ).status_code == 404
    await other.aclose()
    await c.aclose()


async def test_undeploy_drops_the_webhook_secret(app, fake_target, no_containers):
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    first, _ = await deploy_now(app, c, pid)
    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 200
    rt = await runtime(app, pid)
    assert rt.webhook_secret_sealed is None and rt.agent_token_sealed is None
    again, _ = await deploy_now(app, c, pid)
    new = again.json()["webhookSecret"]
    assert _secret_ok(new) and new != first.json()["webhookSecret"]
    await c.aclose()


async def test_undeploy_ends_its_tasks_and_still_sends_their_webhooks(
    app, running, fake_target, no_containers, hooks, monkeypatch
):
    """Undeploy with a running and a queued task: both end `cancelled` with a plain sentence
    (none ends UNEXPECTED for want of the revoked token), and both webhooks are delivered,
    signed with the agent's secret. The next deploy makes a new secret."""
    from agents.task.conftest import new_task
    from zerolag.agents.task import admission
    from zerolag.agents.task.store import TaskStore

    monkeypatch.setitem(durable.SHAPE_WORKFLOWS, "research", "agents.task.noop_task")
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    first, _ = await deploy_now(app, c, pid)
    secret = first.json()["webhookSecret"]
    store = TaskStore(app.state.sessionmaker, AgentScope(pid, "deployed"))
    hook = "https://hooks.example.com/done"
    long = {"steps": 200, "delay": 0.1}
    busy = await new_task(store, long, webhook_url=hook, concurrency=1)
    waiting = await new_task(store, long, webhook_url=hook, concurrency=1)
    assert await admission.admit(app) == 1
    await _until(lambda: _status_is(store, busy.id, "running"))
    assert (await store.get(waiting.id)).workflow_id is None

    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 200, r.text
    for task_id in (busy.id, waiting.id):
        got = await store.get(task_id)
        assert got.status == "cancelled" and got.error == messages.TAKEN_OFFLINE
        assert await store.event_seq(task_id, "status:end") is not None
    await _until(lambda: _count(hooks, 2))
    assert len(hooks) == 2
    for request in hooks:
        assert webhooks.verify(secret, request.headers, request.content)
        assert json.loads(request.content)["task"]["status"] == "cancelled"
    assert {json.loads(h.content)["task"]["id"] for h in hooks} == {busy.id, waiting.id}
    await asyncio.sleep(0.5)  # the running workflow was cancelled: nothing ends it again
    for task_id in (busy.id, waiting.id):
        assert (await store.get(task_id)).error == messages.TAKEN_OFFLINE
    assert await admission.admit(app) == 0

    again, _ = await deploy_now(app, c, pid)
    new = again.json()["webhookSecret"]
    assert _secret_ok(new) and new != secret
    await c.aclose()


async def _status_is(store, task_id: str, status: str) -> bool:
    return (await store.get(task_id)).status == status


async def _count(seen: list, n: int) -> bool:
    return len(seen) >= n


# --- moving a task container ----------------------------------------------------------------


async def test_task_container_moves_with_history_and_secret(
    app, running, fake_target, quick_move, hooks
):
    async with template_tasks() as t:
        done = await t.task("succeeded", webhook_url=HOOK, result={"report": "Shop A wins"})
        busy = await t.task("running", webhook_url=HOOK)
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    c, pid, key = a["c"], a["pid"], a["key"]
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200, r.text
    assert "apiKey" not in r.json() and "webhookSecret" not in r.json()  # both kept
    assert shown["status"] == "running" and shown["error"] is None

    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.legacy_copied_at is not None
    assert sealed_secret(app, rt) == SECRET  # the container's own secret
    assert NAME not in fake_target.containers and VOLUME in fake_target.volumes
    tokens = await agent_tokens(app, a["owner"])
    assert [t.id for t in tokens if t.revoked_at is None] == [rt.agent_token_id]
    assert unseal(rt.agent_token_sealed, app.state.settings) == a["token"]  # kept, still fits

    async with public_client(app) as pub:  # the history, with the same key
        got = await pub.get(f"/agents/refund-helper/v1/tasks/{done}", headers=bearer(key))
        moved = await pub.get(f"/agents/refund-helper/v1/tasks/{busy}", headers=bearer(key))
    assert got.status_code == 200, got.text
    assert got.json()["status"] == "succeeded" and got.json()["result"] == {"report": "Shop A wins"}
    assert moved.json()["status"] == "interrupted"
    assert moved.json()["error"] == messages.INTERRUPTED_UPDATE

    # The interrupted task's webhook is sent once, from inside Zerolag, and a receiver that
    # knows only the container's secret verifies it.
    store = native_store(app, pid)
    await _until(lambda: store.deliveries(busy))
    await asyncio.sleep(0.3)  # a second one would show
    [sent] = [q for q in hooks if q.headers["webhook-id"].startswith(busy)]
    assert webhooks.verify(SECRET, sent.headers, sent.content)
    body = json.loads(sent.content)
    assert body["task"]["id"] == busy and body["type"] == "task.interrupted"
    assert [q for q in hooks if q.headers["webhook-id"].startswith(done)] == []
    assert len(await store.deliveries(busy)) == 1
    await c.aclose()


async def test_running_task_waits_then_interrupted(app, running, fake_target, quick_move, hooks):
    """New tasks are refused while the container's tasks finish; one that ends inside the
    bound is copied as it ended, one still running after it ends `interrupted`."""
    quick_move(1.5)
    async with template_tasks() as t:
        quick = await t.task("running")
        slow = await t.task("running")
        a = await legacy_task_agent(app, fake_target, t.bytes())
        c, pid, key = a["c"], a["pid"], a["key"]
        started = time.monotonic()
        r = await c.post(f"/api/projects/{pid}/deploy", json={})
        assert r.status_code == 200 and r.json()["status"] == "deploying"
        async with public_client(app) as pub:
            refused = await pub.post(
                "/agents/refund-helper/v1/tasks", json={"input": "q"}, headers=bearer(key)
            )
            mcp = await pub.post(
                "/agents/refund-helper/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "start_task", "arguments": {"input": "q"}}},
                headers=bearer(key),
            )  # fmt: skip
            a2a = await pub.post(
                "/agents/refund-helper/a2a",
                json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {}},
                headers=bearer(key),
            )
            reading = await pub.get("/agents/refund-helper/v1/tasks", headers=bearer(key))
        assert refused.status_code == 503 and refused.json() == DRAINING
        assert mcp.status_code == 503 and a2a.status_code == 503
        assert reading.status_code == 200  # the container still answers everything else
        assert not any(call["path"] == "/v1/tasks" and call["method"] == "POST"
                       for call in a["stub"].calls)  # fmt: skip
        assert (await runtime(app, pid)).deployed_container == NAME  # still the container's

        await t.finish(quick, "succeeded")
        put_db(fake_target, t.bytes())
        await deploy.settle(app, pid)
    assert time.monotonic() - started >= 1.5  # it waited the bound for `slow`
    store = native_store(app, pid)
    assert (await store.get(quick)).status == "succeeded"
    assert (await store.get(slow)).status == "interrupted"
    assert (await store.get(slow)).error == messages.INTERRUPTED_UPDATE
    assert await store.event_seq(slow, "status:end") is not None
    async with public_client(app) as pub:  # moved: new tasks are taken again
        made = await pub.post(
            "/agents/refund-helper/v1/tasks", json={"input": "q"}, headers=bearer(key)
        )
    assert made.status_code == 202, made.text
    await c.aclose()


async def test_move_ends_as_soon_as_the_tasks_do(app, running, fake_target, quick_move):
    quick_move(30)
    async with template_tasks() as t:
        await t.task("succeeded")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    started = time.monotonic()
    _r, shown = await deploy_now(app, a["c"], a["pid"])
    assert shown["status"] == "running" and time.monotonic() - started < 10
    await a["c"].aclose()


async def test_move_failure_keeps_container(app, running, fake_target, quick_move):
    a = await legacy_task_agent(app, fake_target, None)  # its tasks can't be read
    c, pid, key = a["c"], a["pid"], a["key"]
    before = await runtime(app, pid)
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200
    assert shown["status"] == "running" and shown["error"] == MOVE_FAILED
    rt = await runtime(app, pid)
    assert rt.deployed_container == NAME and rt.legacy_copied_at is None
    assert rt.agent_key_hash == before.agent_key_hash and rt.webhook_secret_sealed is None
    assert fake_target.containers[NAME].status == "running"
    async with public_client(app) as pub:  # it serves, and takes new tasks again
        made = await pub.post(
            "/agents/refund-helper/v1/tasks", json={"input": "q"}, headers=bearer(key)
        )
    assert made.status_code != 503
    assert any(call["method"] == "POST" for call in a["stub"].calls)
    assert not await legacy.has_deployed_rows(app, pid)
    await c.aclose()


async def test_an_unreadable_file_while_waiting_keeps_the_container(
    app, running, fake_target, quick_move
):
    a = await legacy_task_agent(app, fake_target, b"garbage")
    _r, shown = await deploy_now(app, a["c"], a["pid"])
    assert shown["status"] == "running" and shown["error"] == MOVE_FAILED
    assert fake_target.containers[NAME].status == "running"
    assert (await runtime(app, a["pid"])).deployed_container == NAME
    await a["c"].aclose()


async def test_an_undeployed_task_agent_moves_from_its_volume(app, running, fake_target):
    async with template_tasks() as t:
        done = await t.task("succeeded")
        busy = await t.task("running")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    c, pid = a["c"], a["pid"]
    fake_target.images[f"zerolag-agent/refund-helper:{a['build_id']}"] = {}
    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 200 and NAME not in fake_target.containers
    again, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    new = again.json()["webhookSecret"]  # the container's went with it
    assert _secret_ok(new) and new != SECRET
    store = native_store(app, pid)
    assert (await store.get(done)).status == "succeeded"
    assert (await store.get(busy)).status == "interrupted"
    assert await store.event_seq(busy, "status:end") is not None
    assert (await runtime(app, pid)).legacy_copied_at is not None
    await c.aclose()


async def test_startup_finishes_a_task_move_whose_last_copy_failed(
    app, running, fake_target, quick_move, monkeypatch
):
    async with template_tasks() as t:
        busy = await t.task("running")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    c, pid = a["c"], a["pid"]
    real = legacy.copy_from_container

    async def second_fails(app_, project_id, container, build_id=None, *, update=True, kind="runs"):
        if not getattr(second_fails, "done", False):
            second_fails.done = True
            return await real(app_, project_id, container, build_id, update=update, kind=kind)
        raise legacy.LegacyUnreadable

    monkeypatch.setattr(legacy, "copy_from_container", second_fails)
    _r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running"
    rt = await runtime(app, pid)
    assert rt.legacy_copied_at is None and fake_target.containers[NAME].status == "exited"
    store = native_store(app, pid)
    assert await store.event_seq(busy, "status:end") is None  # not ended until fully moved

    monkeypatch.setattr(legacy, "copy_from_container", real)
    await deploy.startup(app)
    rt = await runtime(app, pid)
    assert rt.legacy_copied_at is not None
    assert await store.event_seq(busy, "status:end") is not None
    assert (await store.get(busy)).status == "interrupted"
    await c.aclose()


# --- fix round 1 ----------------------------------------------------------------------------


async def test_webhooks_the_container_owed_start_again_at_the_move(
    app, running, fake_target, quick_move, hooks
):
    """A finished task whose delivery was being retried (a 500, next try due) and one whose
    first attempt never started get their webhook at the move, once each, signed with the
    container's secret; one already answered 2xx gets none."""
    async with template_tasks() as t:
        retrying = await t.task("succeeded", webhook_url=HOOK, delivered=500)
        untried = await t.task("failed", webhook_url=HOOK, delivered=None)
        answered = await t.task("succeeded", webhook_url=HOOK)
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    _r, shown = await deploy_now(app, a["c"], a["pid"])
    assert shown["status"] == "running", shown

    def sent_for(task_id):
        return [q for q in hooks if q.headers["webhook-id"].startswith(task_id)]

    await _until(lambda: _true(sent_for(retrying) and sent_for(untried)))
    await asyncio.sleep(0.3)  # a second one would show
    [again] = sent_for(retrying)
    [first] = sent_for(untried)
    for q, task_id, status in ((again, retrying, "succeeded"), (first, untried, "failed")):
        assert webhooks.verify(SECRET, q.headers, q.content)
        assert q.headers["webhook-id"] == f"{task_id}:{status}"  # receivers dedupe on it
    assert sent_for(answered) == []
    await a["c"].aclose()


async def _true(value):
    return bool(value)


async def test_a_failed_poll_keeps_the_wait_going(
    app, running, fake_target, quick_move, monkeypatch
):
    """A tasks file read mid-write (or Docker busy) while waiting isn't a failed move: the
    wait goes on; only the copy after it must read."""
    quick_move(5)
    async with template_tasks() as t:
        busy = await t.task("running")
        a = await legacy_task_agent(app, fake_target, t.bytes())
        real = legacy.unfinished_tasks
        polls = []

        async def torn_once(app_, container):
            polls.append(container)
            if len(polls) == 1:
                raise legacy.LegacyUnreadable
            return await real(app_, container)

        monkeypatch.setattr(legacy, "unfinished_tasks", torn_once)
        r = await a["c"].post(f"/api/projects/{a['pid']}/deploy", json={})
        assert r.status_code == 200
        await _until(lambda: _true(len(polls) >= 2))
        await t.finish(busy, "succeeded")
        put_db(fake_target, t.bytes())
        await deploy.settle(app, a["pid"])
    rt = await runtime(app, a["pid"])
    assert rt.deployed_status == "running" and rt.last_error is None
    assert rt.deployed_container == AgentScope(a["pid"], "deployed").name()
    assert (await native_store(app, a["pid"]).get(busy)).status == "succeeded"
    await a["c"].aclose()


async def test_recovery_leaves_an_unfinished_move_to_the_deploy(
    app, running, fake_target, quick_move, monkeypatch
):
    """The API's startup runs the task recovery before the deploys' move resumption: its
    sweeps leave a move's copied tasks alone, so the second copy still sees what the
    container did in its last seconds (the two-failure case: last copy failed, then a
    restart)."""
    async with template_tasks() as t:
        busy = await t.task("running", webhook_url=HOOK)
        a = await legacy_task_agent(app, fake_target, t.bytes())
        c, pid = a["c"], a["pid"]
        real = legacy.copy_from_container

        async def second_fails(app_, project_id, container, build_id=None, *, update=True, kind="runs"):  # fmt: skip
            if not getattr(second_fails, "done", False):
                second_fails.done = True
                return await real(app_, project_id, container, build_id, update=update, kind=kind)
            raise legacy.LegacyUnreadable

        monkeypatch.setattr(legacy, "copy_from_container", second_fails)
        await deploy_now(app, c, pid)
        assert (await runtime(app, pid)).legacy_copied_at is None
        # It finished during the container's stop grace.
        await t.finish(busy, "succeeded", delivered=None)
        put_db(fake_target, t.bytes())
    monkeypatch.setattr(legacy, "copy_from_container", real)
    store = native_store(app, pid)
    report = await durable.recover(app)
    assert report.ends_written == 0 and report.webhooks_started == 0
    assert await store.event_seq(busy, "status:end") is None
    await deploy.startup(app)
    got = await store.get(busy)
    assert got.status == "succeeded" and got.error is None  # the container's own ending
    assert (await store.events_after(busy, 0))[-1].data == {"status": "succeeded"}
    assert (await runtime(app, pid)).legacy_copied_at is not None
    await c.aclose()


async def test_revert_and_the_v1_deploy_reach_the_native_task_deploy(
    app, running, fake_target, no_containers, client
):
    from test_outside_routes import _auth
    from test_personal_tokens import _make

    from zerolag.generate.models import Build as BuildRow
    from zerolag.generate.models import BuildFile
    from zerolag.versions import store as versions

    c, owner = await login(app)
    pid, first = await _ready_task_project(app, owner)
    async with app.state.sessionmaker() as s:
        b1 = await s.get(BuildRow, first)
        await versions.add_version(s, b1, "plan", app.state.settings)
        b2 = BuildRow(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b2)
        await s.flush()
        files = await s.scalars(select(BuildFile).where(BuildFile.build_id == first))
        s.add_all(BuildFile(build_id=b2.id, path=f.path, content=f.content) for f in files)
        await versions.add_version(s, b2, "plan", app.state.settings)
        await s.commit()
        second = b2.id
    _t, token = await _make(app, owner, permissions=["deploy"], confirm_risky=False)
    r = await client.post(f"/v1/agents/{pid}/deploy", headers=_auth(token))
    assert r.status_code == 202, r.text
    await settle_all(app)
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == second and rt.deployed_status == "running"
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    secret = sealed_secret(app, rt)

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    await settle_all(app)
    rt = await runtime(app, pid)
    assert rt.deployed_build_id == first and rt.deployed_status == "running"
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert sealed_secret(app, rt) == secret and rt.agent_token_sealed
    assert fake_target.containers == {}
    await c.aclose()
