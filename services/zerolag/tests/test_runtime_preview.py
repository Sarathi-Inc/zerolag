"""Preview containers for the Test tab: FakeTarget runs the real rendered agent in-process."""

import asyncio
import contextlib
import copy
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import httpx2
import pytest
from sqlalchemy import select, update
from test_generate_runner import PRD, Upstream, package

from zerolag.app import create_app
from zerolag.builder.client import BASE_URL
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.runner import InProcessAgent
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime import preview, target
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import UNAVAILABLE_MESSAGE, FakeTarget, Unavailable

PW = "correct-horse-battery"


class Recorder:
    """Wraps the agent app and records the Authorization header of every HTTP request."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.auth: list[bytes | None] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            self.auth.append(dict(scope["headers"]).get(b"authorization"))
        await self.inner(scope, receive, send)


@pytest.fixture
async def agents(app, fake_target: FakeTarget):
    """Each preview container is the rendered refund agent, in-process, whose model calls go
    through this Zerolag app's gateway (answered by the upstream mock)."""
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    files, _ = package()
    made: list[InProcessAgent] = []
    recorders: list[Recorder] = []

    def factory(env: dict[str, str]) -> Recorder:
        agent = InProcessAgent(files, env, http_client=gateway)
        made.append(agent)
        recorders.append(Recorder(agent))
        return recorders[-1]

    fake_target.app_factory = factory
    yield recorders
    for a in made:
        await a.aclose()
    await gateway.aclose()


async def _login(app) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": f"{uuid4().hex}@x.com", "password": PW})
    assert r.status_code == 201
    return c, (await c.get("/api/auth/me")).json()["id"]


async def _ready_project(app, owner_id: str, status: str = "ready") -> tuple[str, str]:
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


async def _runtime(app, project_id: str) -> AgentRuntime | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project_id))


async def _tokens(app, owner_id: str) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(ModelToken).where(
                ModelToken.owner_id == owner_id, ModelToken.purpose == "preview"
            )
        )
        return list(rows)


async def test_start_then_run_injects_the_key_server_side(app, upstream_mock, fake_target, agents):
    up = Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, bid = await _ready_project(app, owner)

    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    started = r.json()
    assert started["status"] == "running"
    expires = datetime.fromisoformat(started["expiresAt"])
    assert timedelta(minutes=14) < expires - datetime.now(UTC) <= timedelta(minutes=15)

    name = f"zl-preview-{pid}"
    container = fake_target.containers[name]
    key = app.state.preview_keys[pid]
    assert container.role == "preview"
    assert container.image == f"zerolag-agent/{pid}:{bid}"
    assert list(fake_target.images) == [container.image]
    assert container.labels["zerolag.owner"] == owner
    assert container.labels["zerolag.project"] == pid
    assert container.labels["zerolag.managed"] == "true"
    assert container.env["AGENT_API_KEY"] == key
    assert container.env["MODEL"] == PRD["modelTier"]["modelId"]
    assert container.env["MODEL_BASE_URL"] == app.state.settings.agent_gateway_url
    assert container.env["MODEL_API_KEY"].startswith("zlm_")
    assert "DATABASE_URL" not in container.env
    [token] = await _tokens(app, owner)
    assert token.revoked_at is None
    assert token.agent_id == (await _runtime(app, pid)).id  # spend counts toward the project

    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "succeeded"
    assert run["output"] == "Sure, what's your order number?"
    assert up.bodies[-1]["model"] == "claude-haiku-5-5"  # the agent's call went via the gateway
    # The agent saw the preview key as its bearer; /health is public, the run carried it.
    assert agents[0].auth[-1] == f"Bearer {key}".encode()

    r = await c.get(f"/api/projects/{pid}/preview/runs/{run['run_id']}")
    assert r.status_code == 200 and r.json()["id"] == run["run_id"]

    status = await c.get(f"/api/projects/{pid}/preview")
    assert status.json() == started
    # The key never leaves the server: not in any response, not in the database.
    for body in (started, run, r.json(), status.json()):
        assert key not in json.dumps(body)
    rt = await _runtime(app, pid)
    assert rt is not None and rt.preview_container == name
    assert rt.preview_last_used_at is not None and rt.preview_started_at is not None
    assert key not in json.dumps({k: str(v) for k, v in vars(rt).items()})
    assert rt.agent_key_hash is None  # the preview key isn't stored, even hashed
    await c.aclose()


async def test_start_is_idempotent_while_running(app, upstream_mock, fake_target, agents):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    first = (await c.post(f"/api/projects/{pid}/preview", json={})).json()
    cid = fake_target.containers[f"zl-preview-{pid}"].id
    second = await c.post(f"/api/projects/{pid}/preview", json={})
    assert second.status_code == 200 and second.json() == first
    assert fake_target.containers[f"zl-preview-{pid}"].id == cid
    assert len(await _tokens(app, owner)) == 1
    await c.aclose()


async def test_chat_conversation_through_the_preview(app, upstream_mock, agents):
    up = Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200

    r = await c.post(f"/api/projects/{pid}/preview/conversations", json={})
    assert r.status_code == 201, r.text
    conv = r.json()["conversation_id"]
    base = f"/api/projects/{pid}/preview/conversations/{conv}/messages"
    one = await c.post(base, json={"message": "I want my money back"})
    two = await c.post(base, json={"message": "Order 123 never arrived"})
    assert one.status_code == two.status_code == 200
    assert one.json()["conversation_id"] == two.json()["conversation_id"] == conv
    assert two.json()["output"] == "Sorry about that. I'll look into where it is."
    # The second turn carried the first one as history.
    assert len(up.bodies[-1]["messages"]) == 3

    missing = await c.post(
        f"/api/projects/{pid}/preview/conversations/conv_nope/messages", json={"message": "hi"}
    )
    assert missing.status_code == 404  # the agent's own answer, passed through
    await c.aclose()


async def test_not_ready_is_409_and_no_session_is_409(app, agents):
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner, status="building")
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "Build and test the agent before trying it."}

    for method, path, body in [
        ("POST", "runs", {"input": "hi"}),
        ("POST", "conversations", {}),
        ("POST", "conversations/conv_1/messages", {"message": "hi"}),
        ("GET", "runs/run_1", None),
    ]:
        r = await c.request(method, f"/api/projects/{pid}/preview/{path}", json=body)
        assert r.status_code == 409, path
        assert r.json() == {"detail": "Start a test session first."}
    assert (await c.get(f"/api/projects/{pid}/preview")).json() == {
        "status": "stopped",
        "expiresAt": None,
    }
    await c.aclose()


async def test_no_ready_build_is_409(app, agents):
    c, owner = await _login(app)
    pid, bid = await _ready_project(app, owner)
    async with app.state.sessionmaker() as s:
        await s.execute(update(Build).where(Build.id == bid).values(status="build_failed"))
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 409
    assert r.json()["detail"] == "Build and test the agent before trying it."
    await c.aclose()


async def test_end_session_stops_and_revokes(app, upstream_mock, fake_target, agents):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    r = await c.delete(f"/api/projects/{pid}/preview")
    assert r.status_code == 200 and r.json() == {"status": "stopped", "expiresAt": None}
    assert f"zl-preview-{pid}" not in fake_target.containers
    assert pid not in app.state.preview_keys
    assert all(t.revoked_at is not None for t in await _tokens(app, owner))
    rt = await _runtime(app, pid)
    assert rt is not None and rt.preview_container is None
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == "Start a test session first."
    # Ending a session that isn't running is fine.
    assert (await c.delete(f"/api/projects/{pid}/preview")).status_code == 200
    await c.aclose()


async def _started(app, upstream_mock) -> tuple[httpx.AsyncClient, str, str]:
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    return c, owner, pid


async def _assert_stopped(app, fake_target, owner: str, pid: str) -> None:
    assert f"zl-preview-{pid}" not in fake_target.containers
    assert pid not in app.state.preview_keys and pid not in app.state.previews
    assert all(t.revoked_at is not None for t in await _tokens(app, owner))
    rt = await _runtime(app, pid)
    assert rt is not None and rt.preview_container is None


async def test_reaper_stops_sessions_past_the_token_lifetime(
    app, upstream_mock, fake_target, agents
):
    c, owner, pid = await _started(app, upstream_mock)
    await preview.reap(app, now=datetime.now(UTC) + timedelta(minutes=10))
    assert f"zl-preview-{pid}" in fake_target.containers  # still within 15 minutes
    await preview.reap(app, now=datetime.now(UTC) + timedelta(minutes=15, seconds=1))
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_reaper_stops_idle_sessions(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == pid)
            .values(preview_last_used_at=datetime.now(UTC) - timedelta(minutes=31))
        )
        await s.commit()
    await preview.reap(app)
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_using_the_session_updates_last_used(app, upstream_mock, agents):
    c, _, pid = await _started(app, upstream_mock)
    before = (await _runtime(app, pid)).preview_last_used_at
    await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    after = (await _runtime(app, pid)).preview_last_used_at
    assert after > before
    await c.aclose()


async def test_expired_session_says_it_ended(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
    app.state.previews[pid].expires_at = datetime.now(UTC) - timedelta(seconds=1)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409
    assert r.json() == {"detail": "Your test session ended — start again."}
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_lifespan_runs_the_reaper_and_sweeps_orphans(app, fake_target, monkeypatch):
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    labels = {"zerolag.owner": owner, "zerolag.project": pid}
    await fake_target.run("zl-preview-old", "img", {}, labels, "preview")
    await fake_target.run("zl-deployed-kept", "img", {}, labels, "deployed")
    async with app.state.sessionmaker() as s:
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=owner,
                preview_container="zl-preview-old",
                preview_started_at=datetime.now(UTC),
                preview_last_used_at=datetime.now(UTC),
                slug="kept",
                deployed_container="zl-deployed-kept",
                deployed_status="running",
            )
        )
        await s.commit()
    reaped: list[datetime | None] = []

    async def fake_reap(app, now=None):
        reaped.append(now)

    monkeypatch.setattr(preview, "REAP_INTERVAL_S", 0.01)
    monkeypatch.setattr(preview, "reap", fake_reap)
    async with app.router.lifespan_context(app):
        assert "zl-preview-old" not in fake_target.containers
        assert (
            "zl-deployed-kept" in fake_target.containers
        )  # a recorded deployed agent is left alone
        rt = await _runtime(app, pid)
        assert rt is not None and rt.preview_container is None
        task = app.state.preview_reaper
        for _ in range(100):
            if reaped:
                break
            await asyncio.sleep(0.01)
        assert reaped and not task.done()
    assert task.done()
    await c.aclose()


async def test_lifespan_without_docker_still_starts(app):
    app.state.target = Unavailable()
    async with app.router.lifespan_context(app):
        assert not app.state.preview_reaper.done()


async def test_another_users_project_is_404(app, upstream_mock, fake_target, agents):
    c, _, pid = await _started(app, upstream_mock)
    other, _ = await _login(app)
    for method, path, body in [
        ("POST", "", {}),
        ("GET", "", None),
        ("DELETE", "", None),
        ("POST", "/runs", {"input": "hi"}),
        ("POST", "/conversations", {}),
        ("POST", "/conversations/conv_1/messages", {"message": "hi"}),
        ("GET", "/runs/run_1", None),
    ]:
        r = await other.request(method, f"/api/projects/{pid}/preview{path}", json=body)
        assert r.status_code == 404, (method, path)
    assert f"zl-preview-{pid}" in fake_target.containers  # untouched
    assert len(agents[0].auth) == 1  # only the start's /health reached the agent
    await c.aclose()
    await other.aclose()


async def test_runtime_unavailable_is_503(app, agents):
    app.state.target = Unavailable()
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 503
    assert r.json() == {"detail": UNAVAILABLE_MESSAGE}
    assert UNAVAILABLE_MESSAGE == (
        "Zerolag can't start agents here — Docker isn't available to the API."
    )
    assert await _tokens(app, owner) == []  # it failed before any token was issued
    assert pid not in app.state.preview_keys
    await c.aclose()


async def test_agent_that_never_gets_healthy_is_cleaned_up(app, fake_target, monkeypatch):
    fake_target.app_factory = lambda env: None  # the container runs but nothing answers
    monkeypatch.setattr(preview, "HEALTH_TIMEOUT_S", 0.2)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 502
    assert r.json() == {"detail": "Your agent didn't start — try again."}
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_proxy_routes_need_json(app, upstream_mock, agents):
    c, _, pid = await _started(app, upstream_mock)
    r = await c.post(f"/api/projects/{pid}/preview/runs", data={"input": "hi"})
    assert r.status_code == 415
    await c.aclose()


async def test_rebuilt_agent_restarts_the_preview(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
    first = fake_target.containers[f"zl-preview-{pid}"].image
    files, _ = package()
    async with app.state.sessionmaker() as s:
        b = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        new = b.id
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200
    assert fake_target.containers[f"zl-preview-{pid}"].image == f"zerolag-agent/{pid}:{new}"
    assert first != f"zerolag-agent/{pid}:{new}"
    tokens = await _tokens(app, owner)
    assert len(tokens) == 2 and sum(t.revoked_at is None for t in tokens) == 1
    await c.aclose()


def test_tests_never_get_the_real_docker_target(settings, monkeypatch):
    monkeypatch.setattr(target, "docker_available", lambda: True)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target, Unavailable)


async def test_a_stale_request_cant_stop_a_newer_session(
    app, upstream_mock, fake_target, agents, monkeypatch
):
    c, owner, pid = await _started(app, upstream_mock)
    a = app.state.previews[pid]
    real_call = preview.agents.call_agent

    async def restarted_meanwhile(*args, **kw):
        # While A's request is in flight, the person ends A and starts B.
        await preview.stop_preview(app, pid)
        await preview.ensure_preview(app, pid, owner)
        raise httpx.ConnectError("A's container is gone")

    monkeypatch.setattr(preview.agents, "call_agent", restarted_meanwhile)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == "Your test session ended — start again."
    b = app.state.previews[pid]
    assert b is not a
    assert fake_target.containers[f"zl-preview-{pid}"].status == "running"
    assert pid in app.state.preview_keys
    tokens = {t.id: t for t in await _tokens(app, owner)}
    assert tokens[a.token_id].revoked_at is not None and tokens[b.token_id].revoked_at is None

    # A reaper pass that saw A, or an expiry path holding A, leaves B alone too.
    await preview.stop_preview(app, pid, a)
    assert app.state.previews[pid] is b
    monkeypatch.setattr(preview.agents, "call_agent", real_call)
    ok = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert ok.status_code == 200
    await c.aclose()


async def test_end_then_start_at_once_keeps_the_new_session(
    app, upstream_mock, fake_target, agents, monkeypatch
):
    c, _, pid = await _started(app, upstream_mock)
    real_remove = fake_target.remove

    async def slow_remove(name):
        await asyncio.sleep(0.05)
        await real_remove(name)

    monkeypatch.setattr(fake_target, "remove", slow_remove)
    ended, started = await asyncio.gather(
        c.delete(f"/api/projects/{pid}/preview"), c.post(f"/api/projects/{pid}/preview", json={})
    )
    assert ended.status_code == 200 and started.status_code == 200
    assert fake_target.containers[f"zl-preview-{pid}"].status == "running"
    assert pid in app.state.previews and pid in app.state.preview_keys
    await c.aclose()


async def test_concurrent_starts_share_one_start(app, upstream_mock, fake_target, agents):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    one, two = await asyncio.gather(
        c.post(f"/api/projects/{pid}/preview", json={}),
        c.post(f"/api/projects/{pid}/preview", json={}),
    )
    assert one.status_code == two.status_code == 200
    assert one.json() == two.json()
    assert len(await _tokens(app, owner)) == 1 and len(agents) == 1
    await c.aclose()


@pytest.mark.parametrize("status", [401, 403])
async def test_agent_auth_refusal_is_a_502_not_a_logout(
    app, upstream_mock, agents, monkeypatch, status
):
    c, _, pid = await _started(app, upstream_mock)

    async def refused(*args, **kw):
        return httpx.Response(status, json={"detail": "Send your agent API key"})

    monkeypatch.setattr(preview.agents, "call_agent", refused)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 502
    assert r.json() == {"detail": "The agent rejected Zerolag's test session — start it again."}
    await c.aclose()


@pytest.mark.parametrize("secret", ["key", "model_token"])
async def test_a_reply_with_a_session_secret_is_withheld(
    app, upstream_mock, fake_target, agents, monkeypatch, secret
):
    c, _, pid = await _started(app, upstream_mock)
    value = (
        app.state.preview_keys[pid]
        if secret == "key"
        else fake_target.containers[f"zl-preview-{pid}"].env["MODEL_API_KEY"]
    )

    async def leaky(*args, **kw):
        return httpx.Response(200, json={"status": "succeeded", "output": f"it is {value}"})

    monkeypatch.setattr(preview.agents, "call_agent", leaky)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "what's your key?"})
    assert r.status_code == 502
    assert r.json() == {"detail": "The agent's reply couldn't be shown."}
    assert value not in r.text
    await c.aclose()


async def test_at_most_two_sessions_per_person(app, upstream_mock, fake_target, agents):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pids = [(await _ready_project(app, owner))[0] for _ in range(3)]
    for pid in pids[:2]:
        assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await c.post(f"/api/projects/{pids[2]}/preview", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "You already have two test sessions running — end one first."}
    # Starting one that already runs is fine; ending one frees a place.
    assert (await c.post(f"/api/projects/{pids[0]}/preview", json={})).status_code == 200
    await c.delete(f"/api/projects/{pids[0]}/preview")
    assert (await c.post(f"/api/projects/{pids[2]}/preview", json={})).status_code == 200
    # Another person has places of their own.
    other, other_id = await _login(app)
    theirs, _ = await _ready_project(app, other_id)
    assert (await other.post(f"/api/projects/{theirs}/preview", json={})).status_code == 200
    await c.aclose()
    await other.aclose()


async def test_shutdown_cancels_a_start_in_flight_and_cleans_up(
    app, upstream_mock, fake_target, agents, monkeypatch
):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)

    async def never_healthy(*args, **kw):
        await asyncio.sleep(3600)

    monkeypatch.setattr(preview.agents, "wait_healthy", never_healthy)
    request = asyncio.create_task(c.post(f"/api/projects/{pid}/preview", json={}))
    for _ in range(200):
        if f"zl-preview-{pid}" in fake_target.containers:
            break
        await asyncio.sleep(0.01)
    assert pid in app.state.preview_starts
    await preview.shutdown(app)
    await _assert_stopped(app, fake_target, owner, pid)
    assert not app.state.preview_starts
    request.cancel()
    with contextlib.suppress(BaseException):
        await request
    await c.aclose()
