"""The bulk move of a task agent still in its container: the same drain as a redeploy (new
tasks refused with 503 while its running tasks get up to `MOVE_WAIT_S` to end), then its
tasks and webhook secret are copied and it is served inside Zerolag with the same key; a
task still running at the deadline ends `interrupted`."""

import asyncio
import time

import httpx
import pytest
from test_runtime_deploy import bearer, runtime, settle_all

from agents.migrate_helpers import finished, moves_of
from agents.native_helpers import _close_native, public_client, settings  # noqa: F401 (fixtures)
from agents.task.legacy_tasks import (
    HOOK,
    NAME,
    SECRET,
    legacy_task_agent,
    native_store,
    put_db,
    template_tasks,
)
from zerolag.agents import migrate
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import durable, messages, webhooks, workflows
from zerolag.assistant.runtime import unseal
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import deploy

PUBLIC = "93.184.216.34"
DRAINING = {"detail": "This agent is restarting. Try again in a minute."}


@pytest.fixture(autouse=True)
async def _settled(app):
    yield
    await settle_all(app)


@pytest.fixture
def quick_move(monkeypatch):
    def go(wait: float) -> None:
        monkeypatch.setattr(deploy, "MOVE_WAIT_S", wait)
        monkeypatch.setattr(deploy, "MOVE_POLL_S", 0.05)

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


async def _until(check, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def test_move_drains_then_moves_a_task_agent(app, running, fake_target, quick_move, hooks):
    quick_move(30)
    async with template_tasks() as t:
        busy = await t.task("running", webhook_url=HOOK)
        a = await legacy_task_agent(app, fake_target, t.bytes())
        pid, key = a["pid"], a["key"]
        run_id = await migrate.start_move(app, a["owner"])
        await _until(lambda: _true(pid in app.state.task_moves))  # draining
        async with public_client(app) as pub:
            refused = await pub.post(
                "/agents/refund-helper/v1/tasks", json={"input": "q"}, headers=bearer(key)
            )
        assert refused.status_code == 503 and refused.json() == DRAINING
        assert (await runtime(app, pid)).deployed_container == NAME  # still the container's
        # The task ends in the container during the drain; its webhook isn't sent yet.
        await t.finish(busy, "succeeded", result={"report": "Shop A wins"}, delivered=None)
        put_db(fake_target, t.bytes())
        run = await finished(app, run_id)
    assert run.status == "done"
    [m] = await moves_of(app, run_id)
    assert (m.group, m.outcome) == ("container", "moved")
    assert m.counts["tasks"] == 1 and m.counts["interrupted"] == 0
    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.legacy_copied_at is not None and NAME not in fake_target.containers
    assert unseal(rt.webhook_secret_sealed, app.state.settings) == SECRET
    async with public_client(app) as pub:
        got = await pub.get(f"/agents/refund-helper/v1/tasks/{busy}", headers=bearer(key))
        events = await pub.get(f"/agents/refund-helper/v1/tasks/{busy}/events", headers=bearer(key))
    assert got.status_code == 200, got.text
    assert got.json()["status"] == "succeeded"
    assert got.json()["result"] == {"report": "Shop A wins"}
    assert events.status_code == 200, events.text
    assert events.text.count("event: note") == 2  # the container's events, in order
    assert events.text.rstrip().endswith('data: {"status":"succeeded"}')
    # The webhook the container owed is sent from inside Zerolag, signed with its secret.
    store = native_store(app, pid)
    await _until(lambda: store.deliveries(busy))
    [sent] = [q for q in hooks if q.headers["webhook-id"].startswith(busy)]
    assert webhooks.verify(SECRET, sent.headers, sent.content)
    await a["c"].aclose()


async def _true(value):
    return value


async def test_a_task_still_running_at_the_deadline_ends_interrupted(
    app, running, fake_target, quick_move, hooks
):
    quick_move(0.3)
    async with template_tasks() as t:
        slow = await t.task("running")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    run = await finished(app, await migrate.start_move(app, a["owner"]))
    [m] = await moves_of(app, run.id)
    assert m.outcome == "moved" and m.counts["tasks"] == 1 and m.counts["interrupted"] == 1
    store = native_store(app, a["pid"])
    task = await store.get(slow)
    assert task.status == "interrupted" and task.error == messages.INTERRUPTED_UPDATE
    assert await store.event_seq(slow, "status:end") is not None
    await a["c"].aclose()


async def test_a_gone_task_container_keeps_its_key_and_webhook_secret(
    app, running, fake_target, quick_move, hooks
):
    quick_move(30)
    async with template_tasks() as t:
        done = await t.task("running", webhook_url=HOOK)
        await t.finish(done, "succeeded", result={"report": "ok"}, delivered=None)
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    pid, key = a["pid"], a["key"]
    await _seal_secret(app, pid, SECRET)
    del fake_target.containers[NAME]
    fake_target.images[f"zerolag-agent/refund-helper:{a['build_id']}"] = {}
    run = await finished(app, await migrate.start_move(app, a["owner"]))
    [m] = await moves_of(app, run.id)
    assert (m.outcome, m.reason) == ("moved", None) and m.counts["tasks"] == 1
    rt = await runtime(app, pid)
    assert rt.deployed_container == AgentScope(pid, "deployed").name()
    assert rt.agent_key_hash == hash_token(key)
    assert unseal(rt.webhook_secret_sealed, app.state.settings) == SECRET
    async with public_client(app) as pub:
        got = await pub.get(f"/agents/refund-helper/v1/tasks/{done}", headers=bearer(key))
    assert got.status_code == 200 and got.json()["status"] == "succeeded"
    # The webhook it owed is signed with the old secret.
    store = native_store(app, pid)
    await _until(lambda: store.deliveries(done))
    [sent] = [q for q in hooks if q.headers["webhook-id"].startswith(done)]
    assert webhooks.verify(SECRET, sent.headers, sent.content)
    await a["c"].aclose()


async def test_a_gone_task_container_without_its_secret_is_skipped(app, running, fake_target):
    a = await legacy_task_agent(app, fake_target, None)
    del fake_target.containers[NAME]
    run = await finished(app, await migrate.start_move(app, a["owner"]))
    [m] = await moves_of(app, run.id)
    assert (m.outcome, m.reason) == ("skipped", migrate.GONE)
    rt = await runtime(app, a["pid"])
    assert rt.deployed_container == NAME and rt.webhook_secret_sealed is None
    await a["c"].aclose()


async def test_a_stopped_task_container_is_moved_without_the_wait(
    app, running, fake_target, quick_move, hooks
):
    quick_move(300)
    async with template_tasks() as t:
        slow = await t.task("running")
        db = t.bytes()
    a = await legacy_task_agent(app, fake_target, db)
    await fake_target.stop(NAME)  # exited: its tasks can't finish
    started = time.monotonic()
    run = await finished(app, await migrate.start_move(app, a["owner"]), timeout=20)
    assert time.monotonic() - started < 20
    [m] = await moves_of(app, run.id)
    assert m.outcome == "moved" and m.counts["interrupted"] == 1
    task = await native_store(app, a["pid"]).get(slow)
    assert task.status == "interrupted" and task.error == messages.INTERRUPTED_UPDATE
    await a["c"].aclose()


async def _seal_secret(app, pid: str, secret: str) -> None:
    from sqlalchemy import select

    from zerolag.assistant.runtime import seal
    from zerolag.runtime.models import AgentRuntime

    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        rt.webhook_secret_sealed = seal(secret, app.state.settings)
        await s.commit()
