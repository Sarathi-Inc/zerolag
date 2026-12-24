"""Test sessions for the Test tab: a chat or io agent's is served inside Zerolag (the native
router, no container). A long-running (`task`) agent's is too since plan 2 (tested in
`tests/agents/task/test_preview.py`); the tests here marked with `container_task_previews`
(or the `stub` agent) keep the container path covered while it stays (plan 3): a FakeTarget
container running a stub or the real rendered agent in-process."""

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
from agents.native_helpers import _close_native, settings  # noqa: F401  (fixtures)
from sqlalchemy import func, select, update
from test_generate_runner import PRD, Upstream, package

from zerolag.agents import config as agent_config
from zerolag.agents.scope import AgentScope
from zerolag.app import create_app
from zerolag.builder.client import BASE_URL
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.runner import InProcessAgent
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime import preview, target
from zerolag.runtime.models import AgentRuntime, PreviewRecord
from zerolag.runtime.target import UNAVAILABLE_MESSAGE, FakeTarget, Unavailable

PW = "correct-horse-battery"


@contextlib.contextmanager
def task_preview_containers():
    """Task agents' Try sessions run as containers in the block, as they did before plan 2."""
    before = agent_config.TRIED_NATIVE
    agent_config.TRIED_NATIVE = tuple(t for t in before if t != "task")
    try:
        yield
    finally:
        agent_config.TRIED_NATIVE = before


@pytest.fixture
def container_task_previews():
    """The whole test tries task agents in containers (the path kept until plan 3)."""
    with task_preview_containers():
        yield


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


async def _record(app, project_id: str, person_id: str) -> PreviewRecord | None:
    """The person's recorded test session of the project, if any."""
    async with app.state.sessionmaker() as s:
        return await s.get(PreviewRecord, (project_id, person_id))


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

    # A chat agent's session is served inside Zerolag: no image, no container.
    assert fake_target.containers == {} and fake_target.images == {}
    [token] = await _tokens(app, owner)
    name = AgentScope(pid, "preview", session=token.id).name()
    session = app.state.previews[(pid, owner)]
    key = app.state.preview_keys[(pid, owner)]
    assert session.container == name and session.build_id == bid and session.owner_id == owner
    assert session.model_token.startswith("zlm_")
    assert await app.state.target.env(name) == {
        "AGENT_API_KEY": key,
        "MODEL_API_KEY": session.model_token,
    }
    assert token.revoked_at is None
    assert token.agent_id == (await _runtime(app, pid)).id  # spend counts toward the project

    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "succeeded"
    assert run["output"] == "Sure, what's your order number?"
    assert up.bodies[-1]["model"] == "claude-haiku-5-5"  # the agent's call went via the gateway
    # The agent takes the preview key as its bearer, and nothing else.
    for bearer, code in ((key, 200), ("not-the-key", 401)):
        seen = await preview.agents.call_agent(app, name, bearer, "GET", "/v1/runs")
        assert seen.status_code == code, seen.text

    r = await c.get(f"/api/projects/{pid}/preview/runs/{run['run_id']}")
    assert r.status_code == 200 and r.json()["id"] == run["run_id"]

    status = await c.get(f"/api/projects/{pid}/preview")
    assert status.json() == started
    # The key never leaves the server: not in any response, not in the database.
    for body in (started, run, r.json(), status.json()):
        assert key not in json.dumps(body)
    rec = await _record(app, pid, owner)
    assert rec is not None and rec.container == name
    assert rec.last_used_at is not None and rec.started_at is not None
    rt = await _runtime(app, pid)
    for row in (rt, rec):
        assert key not in json.dumps({k: str(v) for k, v in vars(row).items()})
    assert rt.agent_key_hash is None  # the preview key isn't stored, even hashed
    await c.aclose()


async def test_start_is_idempotent_while_running(app, upstream_mock, fake_target, agents):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    first = (await c.post(f"/api/projects/{pid}/preview", json={})).json()
    session = app.state.previews[(pid, owner)]
    second = await c.post(f"/api/projects/{pid}/preview", json={})
    assert second.status_code == 200 and second.json() == first
    assert app.state.previews[(pid, owner)] is session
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
    assert (pid, owner) not in app.state.preview_keys
    assert all(t.revoked_at is not None for t in await _tokens(app, owner))
    assert await _record(app, pid, owner) is None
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


async def _preview_rows(app, pid: str) -> int:
    from zerolag.agents.models import NativeConversation, NativeRun

    async with app.state.sessionmaker() as s:
        n = 0
        for model in (NativeRun, NativeConversation):
            n += await s.scalar(
                select(func.count())
                .select_from(model)
                .where(model.project_id == pid, model.env == "preview")
            )
        return n


async def _assert_stopped(app, fake_target, owner: str, pid: str) -> None:
    assert f"zl-preview-{pid}" not in fake_target.containers
    # a chat or io session: its rows and its agent app are gone too
    assert await _preview_rows(app, pid) == 0
    assert not any(k[0].startswith(f"native/{pid}/preview/") for k in app.state.native_apps)
    assert (pid, owner) not in app.state.preview_keys and (pid, owner) not in app.state.previews
    assert all(t.revoked_at is not None for t in await _tokens(app, owner))
    assert await _record(app, pid, owner) is None


async def test_reaper_stops_sessions_past_the_token_lifetime(
    app, upstream_mock, fake_target, agents
):
    c, owner, pid = await _started(app, upstream_mock)
    session = app.state.previews[(pid, owner)]
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200 and await _preview_rows(app, pid) == 1
    await preview.reap(app, now=datetime.now(UTC) + timedelta(minutes=10))
    assert app.state.previews[(pid, owner)] is session  # still within 15 minutes
    assert await app.state.target.status(session.container) == "running"
    await preview.reap(app, now=datetime.now(UTC) + timedelta(minutes=15, seconds=1))
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_reaper_stops_idle_sessions(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(PreviewRecord)
            .where(PreviewRecord.project_id == pid)
            .values(last_used_at=datetime.now(UTC) - timedelta(minutes=31))
        )
        await s.commit()
    await preview.reap(app)
    await _assert_stopped(app, fake_target, owner, pid)
    await c.aclose()


async def test_using_the_session_updates_last_used(app, upstream_mock, agents):
    c, owner, pid = await _started(app, upstream_mock)
    before = (await _record(app, pid, owner)).last_used_at
    await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    after = (await _record(app, pid, owner)).last_used_at
    assert after > before
    await c.aclose()


async def test_expired_session_says_it_ended(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
    app.state.previews[(pid, owner)].expires_at = datetime.now(UTC) - timedelta(seconds=1)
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
                slug="kept",
                deployed_container="zl-deployed-kept",
                deployed_status="running",
            )
        )
        now = datetime.now(UTC)
        s.add(
            PreviewRecord(
                project_id=pid,
                person_id=owner,
                container="zl-preview-old",
                started_at=now,
                last_used_at=now,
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
        assert await _record(app, pid, owner) is None
        task = app.state.preview_reaper
        for _ in range(100):
            if reaped:
                break
            await asyncio.sleep(0.01)
        assert reaped and not task.done()
    assert task.done()
    await c.aclose()


async def test_lifespan_clears_try_and_check_rows_before_dbos_and_recovery(app, monkeypatch):
    """Try sessions' and build checks' rows (their tasks too) go before DBOS launches and the
    task agents' recovery runs, so neither carries on with a task about to be deleted."""
    import zerolag.app as api

    order: list[str] = []
    real_startup = preview.startup

    async def startup(app):
        order.append("cleanup")
        await real_startup(app)

    async def start_jobs(app):
        order.append("dbos")

    async def start_task_agents(app):
        order.append("recover")
        return None

    monkeypatch.setattr(preview, "startup", startup)
    monkeypatch.setattr(api, "_start_jobs", start_jobs)
    monkeypatch.setattr(api, "_start_task_agents", start_task_agents)
    async with app.router.lifespan_context(app):
        pass
    assert order == ["cleanup", "dbos", "recover"]


async def test_lifespan_without_docker_still_starts(app):
    app.state.target = Unavailable()
    async with app.router.lifespan_context(app):
        assert not app.state.preview_reaper.done()


async def test_another_users_project_is_404(app, upstream_mock, fake_target, agents):
    c, owner, pid = await _started(app, upstream_mock)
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
    session = app.state.previews[(pid, owner)]  # untouched
    assert await app.state.target.status(session.container) == "running"
    assert await _preview_rows(app, pid) == 0  # nothing reached the agent
    await c.aclose()
    await other.aclose()


async def test_runtime_unavailable_is_503(app, upstream_mock, agents, container_task_previews):
    app.state.target.inner = Unavailable()  # no Docker: a task agent can't be tried
    chatter, chatter_id = await _login(app)
    chat, _ = await _ready_project(app, chatter_id)  # a chat agent needs no Docker
    assert (await chatter.post(f"/api/projects/{chat}/preview", json={})).status_code == 200
    await chatter.aclose()
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 503
    assert r.json() == {"detail": UNAVAILABLE_MESSAGE}
    assert UNAVAILABLE_MESSAGE == (
        "Zerolag can't start agents here — Docker isn't available to the API."
    )
    assert await _tokens(app, owner) == []  # it failed before any token was issued
    assert (pid, owner) not in app.state.preview_keys
    await c.aclose()


async def test_agent_that_never_gets_healthy_is_cleaned_up(
    app, fake_target, monkeypatch, container_task_previews
):
    fake_target.app_factory = lambda env: None  # the container runs but nothing answers
    monkeypatch.setattr(preview, "HEALTH_TIMEOUT_S", 0.2)
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)  # only a task agent has a container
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
    first = app.state.previews[(pid, owner)]
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200 and await _preview_rows(app, pid) == 1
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
    second = app.state.previews[(pid, owner)]
    assert second.build_id == new and first.build_id != new
    assert second.container != first.container  # a new session, with no rows of the old one's
    assert await _preview_rows(app, pid) == 0
    assert fake_target.containers == {}
    tokens = await _tokens(app, owner)
    assert len(tokens) == 2 and sum(t.revoked_at is None for t in tokens) == 1
    await c.aclose()


def test_tests_never_get_the_real_docker_target(settings, monkeypatch):  # noqa: F811
    monkeypatch.setattr(target, "docker_available", lambda: True)
    app = create_app(settings, provider_keys={})
    assert isinstance(app.state.target.inner, Unavailable)


async def test_a_stale_request_cant_stop_a_newer_session(
    app, upstream_mock, fake_target, agents, monkeypatch
):
    c, owner, pid = await _started(app, upstream_mock)
    a = app.state.previews[(pid, owner)]
    real_call = preview.agents.call_agent

    async def restarted_meanwhile(*args, **kw):
        # While A's request is in flight, the person ends A and starts B.
        await preview.stop_preview(app, pid)
        await preview.ensure_preview(app, pid, owner)
        raise httpx.ConnectError("A's container is gone")

    monkeypatch.setattr(preview.agents, "call_agent", restarted_meanwhile)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == "Your test session ended — start again."
    b = app.state.previews[(pid, owner)]
    assert b is not a
    assert await app.state.target.status(b.container) == "running"
    assert await app.state.target.status(a.container) == "missing"
    assert (pid, owner) in app.state.preview_keys
    tokens = {t.id: t for t in await _tokens(app, owner)}
    assert tokens[a.token_id].revoked_at is not None and tokens[b.token_id].revoked_at is None

    # A reaper pass that saw A, or an expiry path holding A, leaves B alone too.
    await preview.stop_preview(app, pid, a)
    assert app.state.previews[(pid, owner)] is b
    monkeypatch.setattr(preview.agents, "call_agent", real_call)
    ok = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert ok.status_code == 200
    await c.aclose()


async def test_end_then_start_at_once_keeps_the_new_session(
    app, upstream_mock, fake_target, agents, monkeypatch
):
    c, owner, pid = await _started(app, upstream_mock)
    real_delete = preview.store.delete_scope

    async def slow_delete(sessions, scope):
        await asyncio.sleep(0.05)
        await real_delete(sessions, scope)

    monkeypatch.setattr(preview.store, "delete_scope", slow_delete)
    ended, started = await asyncio.gather(
        c.delete(f"/api/projects/{pid}/preview"), c.post(f"/api/projects/{pid}/preview", json={})
    )
    assert ended.status_code == 200 and started.status_code == 200
    assert (pid, owner) in app.state.previews and (pid, owner) in app.state.preview_keys
    assert await app.state.target.status(app.state.previews[(pid, owner)].container) == "running"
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
    assert len(await _tokens(app, owner)) == 1 and len(app.state.previews) == 1
    assert fake_target.containers == {}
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
    c, owner, pid = await _started(app, upstream_mock)
    value = (
        app.state.preview_keys[(pid, owner)]
        if secret == "key"
        else app.state.previews[(pid, owner)].model_token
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
    app, upstream_mock, fake_target, agents, monkeypatch, container_task_previews
):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)  # only a task agent's start waits on health
    fake_target.app_factory = lambda env: StubTaskAgent()

    async def never_healthy(*args, **kw):
        await asyncio.sleep(3600)

    monkeypatch.setattr(preview.agents, "wait_healthy", never_healthy)
    request = asyncio.create_task(c.post(f"/api/projects/{pid}/preview", json={}))
    for _ in range(200):
        if f"zl-preview-{pid}" in fake_target.containers:
            break
        await asyncio.sleep(0.01)
    assert (pid, owner) in app.state.preview_starts
    await preview.shutdown(app)
    await _assert_stopped(app, fake_target, owner, pid)
    assert not app.state.preview_starts
    request.cancel()
    with contextlib.suppress(BaseException):
        await request
    await c.aclose()


# --- task agents: the Test tab for long-running work ----------------------------------------


class StubTaskAgent:
    """An agent's HTTP face: records every request and answers the task routes."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        headers = {k.decode(): v.decode() for k, v in scope["headers"]}
        path = scope["path"]
        self.calls.append(
            {
                "method": scope["method"],
                "path": path,
                "query": scope["query_string"].decode(),
                "body": json.loads(body) if body else None,
                "headers": headers,
            }
        )
        if path.endswith("/events"):
            after = int(headers.get("last-event-id", "0"))
            text = "".join(
                f'id: {i}\nevent: note\ndata: {{"n": {i}}}\n\n' for i in (1, 2, 3) if i > after
            )
            kind, out = b"text/event-stream", text.encode()
        else:
            kind, out = b"application/json", json.dumps({"path": path}).encode()
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", kind)]}
        )
        await send({"type": "http.response.body", "body": out})


async def _ready_task_project(
    app, owner_id: str, task: dict[str, Any] | None = None
) -> tuple[str, str]:
    from task_build_support import TASK, cases, task_package

    files, _ = task_package(cases())
    data = PrdView.model_validate(
        {**copy.deepcopy(PRD), "template": "task", "task": task or TASK, "tools": ["calculator"]}
    ).model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=data["name"], prompt="A task bot", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        b = Build(project_id=p.id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        return p.id, b.id


@pytest.fixture
def stub(fake_target: FakeTarget):
    """A stub task agent in a container: the test tries task agents in containers."""
    agent = StubTaskAgent()
    fake_target.app_factory = lambda env: agent
    with task_preview_containers():
        yield agent


async def test_a_task_preview_has_a_volume_a_long_token_and_a_long_session(app, fake_target, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    expires = datetime.fromisoformat(r.json()["expiresAt"])
    assert timedelta(minutes=34) < expires - datetime.now(UTC) <= timedelta(minutes=35)
    container = fake_target.containers[f"zl-preview-{pid}"]
    assert container.volumes == {f"zl-pdata-{pid}": "/agent/data"}
    assert "WEBHOOK_SECRET" not in container.env
    [token] = await _tokens(app, owner)
    assert token.long_running is True
    assert token.max_tool_calls == 40  # the plan's limit
    assert token.tools == ["calculator"]
    await c.aclose()


async def test_a_chat_preview_has_no_volume_and_a_plain_token(
    app, upstream_mock, fake_target, agents
):
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert fake_target.containers == {} and fake_target.volumes == {}
    [token] = await _tokens(app, owner)
    assert token.long_running is False and token.max_tool_calls is None
    await c.aclose()


@pytest.mark.parametrize(
    ("sent", "forwarded"),
    [
        ({"input": "x", "limits": {"time_minutes": 30}}, 15),
        ({"input": "x", "limits": {"time_minutes": 20}}, 15),
        ({"input": "x"}, 15),
        ({"input": "x", "limits": {}}, 15),
        ({"input": "x", "limits": {"time_minutes": 5, "tool_calls": 9}}, 5),
        ({"input": "x", "limits": {"time_minutes": 15}}, 15),
        ({"input": "x", "limits": {"time_minutes": 14.5}}, 14.5),
        ({"input": "x", "limits": {"time_minutes": None}}, 15),
        ({"input": "x", "limits": {"time_minutes": "30"}}, 15),
        ({"input": "x", "limits": {"time_minutes": True}}, 15),
    ],
)
async def test_the_task_time_limit_is_clamped_to_fifteen_minutes(app, stub, sent, forwarded):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    r = await c.post(f"/api/projects/{pid}/preview/tasks", json=sent)
    assert r.status_code == 200, r.text
    call = stub.calls[-1]
    assert (call["method"], call["path"]) == ("POST", "/v1/tasks")
    assert call["body"]["limits"]["time_minutes"] == forwarded
    assert call["body"]["input"] == "x"
    if "tool_calls" in sent.get("limits", {}):
        assert call["body"]["limits"]["tool_calls"] == 9  # the rest is untouched
    key = app.state.preview_keys[(pid, owner)]
    assert call["headers"]["authorization"] == f"Bearer {key}"
    await c.aclose()


@pytest.mark.parametrize(
    ("sent", "forwarded"),
    [
        ({"input": "x"}, 10),
        ({"input": "x", "limits": {}}, 10),
        ({"input": "x", "limits": {"time_minutes": "30"}}, 10),
        ({"input": "x", "limits": {"time_minutes": 5}}, 5),
    ],
)
async def test_a_missing_time_limit_follows_a_plan_under_fifteen_minutes(
    app, stub, sent, forwarded
):
    """The plan allows 10 minutes: a task that names no time gets 10, not the 15-minute
    cap the agent would refuse as raising its limit."""
    from task_build_support import TASK

    c, owner = await _login(app)
    task = {**TASK, "limits": {**TASK["limits"], "timeMinutes": 10}}
    pid, _ = await _ready_task_project(app, owner, task)
    await c.post(f"/api/projects/{pid}/preview", json={})
    r = await c.post(f"/api/projects/{pid}/preview/tasks", json=sent)
    assert r.status_code == 200, r.text
    assert stub.calls[-1]["body"]["limits"]["time_minutes"] == forwarded
    await c.aclose()


@pytest.mark.parametrize(
    ("given", "plan", "forwarded"),
    [
        (None, 10, 10),
        (None, 30, 15),
        (None, None, 15),
        (20, 10, 15),
        (20, 30, 15),
        (7, 30, 7),
        (float("nan"), 10, 10),
        (float("-inf"), 30, 15),
        (float("inf"), 10, 10),
    ],
)
def test_clamp_task_body(given, plan, forwarded):
    limits = {} if given is None else {"time_minutes": given}
    body = preview.clamp_task_body({"input": "x", "limits": limits}, plan)
    assert body["limits"]["time_minutes"] == forwarded


@pytest.mark.parametrize("sent", [[1, 2], "text", 5])
async def test_a_task_body_that_is_not_an_object_is_refused(app, stub, sent):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    r = await c.post(f"/api/projects/{pid}/preview/tasks", json=sent)
    assert r.status_code == 400
    assert r.json()["detail"] == "Send the task as a JSON object."
    bad_limits = await c.post(
        f"/api/projects/{pid}/preview/tasks", json={"input": "x", "limits": [1]}
    )
    assert bad_limits.status_code == 400
    broken = await c.post(
        f"/api/projects/{pid}/preview/tasks",
        content=b"{nope",
        headers={"content-type": "application/json"},
    )
    assert broken.status_code == 400
    null = await c.post(
        f"/api/projects/{pid}/preview/tasks",
        content=b"null",
        headers={"content-type": "application/json"},
    )
    assert null.status_code == 400
    assert not [x for x in stub.calls if x["path"] == "/v1/tasks"]
    await c.aclose()


async def test_the_task_routes_forward_to_the_agent(app, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    base = f"/api/projects/{pid}/preview/tasks"
    assert (await c.get(base, params={"status": "running", "limit": "5"})).status_code == 200
    assert stub.calls[-1]["path"] == "/v1/tasks"
    assert stub.calls[-1]["query"] in ("status=running&limit=5", "limit=5&status=running")
    assert (await c.get(f"{base}/task_1")).json() == {"path": "/v1/tasks/task_1"}
    assert (await c.get(f"{base}/task_1/items", params={"limit": "2"})).status_code == 200
    assert (stub.calls[-1]["path"], stub.calls[-1]["query"]) == (
        "/v1/tasks/task_1/items",
        "limit=2",
    )
    assert (await c.post(f"{base}/task_1/cancel", json={})).status_code == 200
    assert (stub.calls[-1]["method"], stub.calls[-1]["path"]) == ("POST", "/v1/tasks/task_1/cancel")
    assert (await c.get(f"{base}/bad.id")).status_code == 422  # never reaches the agent
    await c.aclose()


async def test_the_task_event_stream_passes_last_event_id(app, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    url = f"/api/projects/{pid}/preview/tasks/task_1/events"
    r = await c.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert [ln for ln in r.text.splitlines() if ln.startswith("id:")] == ["id: 1", "id: 2", "id: 3"]
    assert "last-event-id" not in stub.calls[-1]["headers"]
    key = app.state.preview_keys[(pid, owner)]
    assert stub.calls[-1]["headers"]["authorization"] == f"Bearer {key}"
    again = await c.get(url, headers={"Last-Event-ID": "2"})
    assert [ln for ln in again.text.splitlines() if ln.startswith("id:")] == ["id: 3"]
    assert stub.calls[-1]["headers"]["last-event-id"] == "2"
    await c.aclose()


class StreamingTransport(httpx.AsyncBaseTransport):
    """Like ASGITransport, but hands the body over as the app produces it, and cancels the
    app when the client closes the response (the way a server sees a disconnect)."""

    def __init__(self, asgi: Any) -> None:
        self.asgi = asgi

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        start: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        sent = False

        async def receive() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": await request.aread(), "more_body": False}
            await asyncio.Event().wait()  # no disconnect message: closing cancels the app
            return {}

        async def send(m: dict) -> None:
            if m["type"] == "http.response.start":
                start.set_result(m)
            elif m.get("body"):
                await queue.put(m["body"])

        async def run() -> None:
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": request.method,
                "scheme": "http",
                "path": request.url.path,
                "raw_path": request.url.raw_path.split(b"?")[0],
                "query_string": request.url.query,
                "root_path": "",
                "headers": [(k.lower(), v) for k, v in request.headers.raw],
                "client": ("test", 1),
                "server": ("test", 80),
                "state": {},
            }
            try:
                await self.asgi(scope, receive, send)
            except Exception as e:  # noqa: BLE001  surface to the waiting request
                if not start.done():
                    start.set_exception(e)
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                while (chunk := await queue.get()) is not None:
                    yield chunk

            async def aclose(self) -> None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        m = await start
        return httpx.Response(m["status"], headers=m["headers"], stream=Body())


async def test_the_event_stream_is_not_buffered_and_ends_with_the_client(
    app, fake_target, container_task_previews
):
    """The first event reaches the client while the agent still holds the stream open, and
    the agent's stream is closed once the client goes."""
    opened, closed, gate = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def agent(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        if not scope["path"].endswith("/events"):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})
            return
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send(
            {"type": "http.response.body", "body": b"id: 1\ndata: {}\n\n", "more_body": True}
        )
        opened.set()
        try:
            await gate.wait()  # held open
        finally:
            closed.set()

    fake_target.app_factory = lambda env: agent
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    await app.state.agent_http.aclose()
    app.state.agent_http = httpx.AsyncClient(transport=StreamingTransport(fake_agents(fake_target)))
    front = httpx.AsyncClient(transport=StreamingTransport(app), base_url="http://test")
    front.cookies.update(c.cookies)
    async with asyncio.timeout(10):
        async with front.stream("GET", f"/api/projects/{pid}/preview/tasks/t_1/events") as r:
            assert r.status_code == 200
            assert await r.aiter_raw().__anext__() == b"id: 1\ndata: {}\n\n"
            assert opened.is_set() and not gate.is_set()
        await closed.wait()  # the agent's side was closed with the client
    await front.aclose()
    await c.aclose()


def fake_agents(fake: FakeTarget) -> Any:
    """One ASGI app that routes by container host, as FakeTarget's transport does."""

    async def route(scope: Any, receive: Any, send: Any) -> None:
        host = dict(scope["headers"])[b"host"].decode().split(":")[0]
        await fake.containers[host].app(scope, receive, send)

    return route


async def test_the_task_routes_need_a_task_agent_and_a_session(app, upstream_mock, agents):
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)  # a chat agent
    early = await c.get(f"/api/projects/{pid}/preview/tasks")
    assert early.status_code == 409 and early.json()["detail"] == preview.NOT_STARTED_MESSAGE
    await c.post(f"/api/projects/{pid}/preview", json={})
    base = f"/api/projects/{pid}/preview"
    for method, path in [
        ("GET", "/tasks"),
        ("POST", "/tasks"),
        ("GET", "/tasks/task_1"),
        ("GET", "/tasks/task_1/items"),
        ("POST", "/tasks/task_1/cancel"),
        ("GET", "/tasks/task_1/events"),
        ("POST", "/restart"),
    ]:
        r = await c.request(method, base + path, json={} if method == "POST" else None)
        assert r.status_code == 404, (method, path, r.text)
        assert r.json()["detail"] == preview.NOT_A_TASK_MESSAGE
    assert preview.NOT_A_TASK_MESSAGE.endswith(".")
    # and another person's project is still just not found
    other, _ = await _login(app)
    assert (await other.get(f"{base}/tasks")).status_code == 404
    await other.aclose()
    await c.aclose()


async def test_restart_runs_the_same_agent_on_the_same_volume(app, fake_target, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    started = (await c.post(f"/api/projects/{pid}/preview", json={})).json()
    name = f"zl-preview-{pid}"
    before = fake_target.containers[name]
    session = app.state.previews[(pid, owner)]
    key = app.state.preview_keys[(pid, owner)]
    r = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    assert r.status_code == 200, r.text
    assert r.json() == started  # the same session, the same expiry
    after = fake_target.containers[name]
    assert after.id != before.id  # a new container ...
    assert after.volumes == before.volumes  # ... on the same data
    assert after.env == before.env and app.state.preview_keys[(pid, owner)] == key
    assert app.state.previews[(pid, owner)] is session
    assert len(await _tokens(app, owner)) == 1 and (await _tokens(app, owner))[0].revoked_at is None
    assert len(fake_target.volumes) == 1
    await c.aclose()


async def test_restart_needs_a_session(app, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    assert r.status_code == 409 and r.json()["detail"] == preview.NOT_STARTED_MESSAGE
    await c.aclose()


async def test_a_restart_that_does_not_come_back_ends_the_session(app, fake_target, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    fake_target.app_factory = lambda env: None  # nothing answers /health any more
    real = preview.HEALTH_TIMEOUT_S
    preview.HEALTH_TIMEOUT_S = 0.2
    try:
        r = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    finally:
        preview.HEALTH_TIMEOUT_S = real
    assert r.status_code in (502, 503)
    assert (pid, owner) not in app.state.previews and (pid, owner) not in app.state.preview_keys
    assert f"zl-preview-{pid}" not in fake_target.containers
    await c.aclose()


async def test_a_task_survives_a_simulated_restart(
    app, upstream_mock, monkeypatch, container_task_previews
):
    """The real task agent, in-process: a task made before /preview/restart is still there
    after it, because the agent's data lives on the preview's volume."""
    from task_build_support import Script

    from zerolag.runtime.inprocess import InProcessTarget

    Script(upstream_mock)
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    target_ = InProcessTarget(model_http=gateway)
    app.state.target = target_
    await app.state.agent_http.aclose()
    app.state.agent_http = target_.client()
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    try:
        assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
        base = f"/api/projects/{pid}/preview/tasks"
        made = await c.post(base, json={"input": "Work out 6*7 and 1+1"})
        assert made.status_code in (200, 201, 202), made.text
        task_id = made.json()["id"]
        for _ in range(100):
            got = (await c.get(f"{base}/{task_id}")).json()
            if got["status"] in ("succeeded", "failed", "cancelled"):
                break
            await asyncio.sleep(0.1)
        assert got["status"] == "succeeded", got
        assert task_id in [t["id"] for t in (await c.get(base)).json()["tasks"]]

        assert (await c.post(f"/api/projects/{pid}/preview/restart", json={})).status_code == 200
        listed = await c.get(base)
        assert task_id in [t["id"] for t in listed.json()["tasks"]]
        assert (await c.get(f"{base}/{task_id}")).json()["status"] == "succeeded"
        # DBOS made its pool the loop's default executor: the target put the old one back
        assert await asyncio.to_thread(lambda: "still works") == "still works"
        await c.delete(f"/api/projects/{pid}/preview")
        assert await asyncio.to_thread(lambda: "still works") == "still works"
    finally:
        await c.delete(f"/api/projects/{pid}/preview")
        await target_.aclose()
        await gateway.aclose()
        await c.aclose()


async def test_a_fresh_session_starts_with_no_data_and_a_restart_keeps_it(app, fake_target, stub):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    vol = f"zl-pdata-{pid}"
    await c.post(f"/api/projects/{pid}/preview", json={})
    assert vol in fake_target.volumes and fake_target.volumes_removed == []
    assert (await c.post(f"/api/projects/{pid}/preview/restart", json={})).status_code == 200
    assert fake_target.volumes_removed == []  # a restart keeps the data
    await c.delete(f"/api/projects/{pid}/preview")
    assert vol in fake_target.volumes  # kept until the next session starts ...
    await c.post(f"/api/projects/{pid}/preview", json={})
    assert fake_target.volumes_removed == [vol]  # ... which begins with none
    await c.aclose()


async def test_the_in_process_data_dir_is_fresh_per_session_but_kept_on_restart(
    app, upstream_mock, container_task_previews
):
    from zerolag.runtime.inprocess import InProcessTarget

    t = InProcessTarget()
    app.state.target = t
    await app.state.agent_http.aclose()
    app.state.agent_http = t.client()
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    vol = t.volume_dir(f"zl-pdata-{pid}")
    try:
        await c.post(f"/api/projects/{pid}/preview", json={})
        # DBOS keeps its checkpoints on the volume too, so a restarted task resumes
        assert (vol / "dbos.sqlite").exists()
        (vol / "marker").write_text("old session")
        await c.post(f"/api/projects/{pid}/preview/restart", json={})
        assert (vol / "marker").exists()
        await c.delete(f"/api/projects/{pid}/preview")
        await c.post(f"/api/projects/{pid}/preview", json={})
        assert not (vol / "marker").exists()
    finally:
        await c.delete(f"/api/projects/{pid}/preview")
        await t.aclose()
        await c.aclose()


def test_secret_prefix_len():
    f = preview._secret_prefix_len
    assert f(b"id: 1\n\n", [b"zlm_abcdef"]) == 0
    assert f(b"data: zl", [b"zlm_abcdef"]) == 2
    assert f(b"x zlm_abcde", [b"zlm_abcdef"]) == 9
    assert f(b"", [b"k"]) == 0


async def test_a_secret_split_across_chunks_never_leaks(app, fake_target, container_task_previews):
    sent: dict[str, bytes] = {}

    def factory(env: dict[str, str]) -> Any:
        key = env["AGENT_API_KEY"].encode()
        sent["key"] = key

        async def agent(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                return
            if not scope["path"].endswith("/events"):
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"{}"})
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            for part in (b"id: 1\ndata: ok\n\n", b"data: " + key[:9], key[9:] + b"\n\n"):
                await send({"type": "http.response.body", "body": part, "more_body": True})
            await send({"type": "http.response.body", "body": b""})

        return agent

    fake_target.app_factory = factory
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    await app.state.agent_http.aclose()
    app.state.agent_http = httpx.AsyncClient(transport=StreamingTransport(fake_agents(fake_target)))
    front = httpx.AsyncClient(transport=StreamingTransport(app), base_url="http://test")
    front.cookies.update(c.cookies)
    async with asyncio.timeout(10):
        r = await front.get(f"/api/projects/{pid}/preview/tasks/t_1/events")
    body = r.content
    assert b"id: 1\ndata: ok\n\n" in body
    assert sent["key"][:5] not in body.replace(b"data: ", b"")  # not even a piece of it
    assert sent["key"] not in body
    await front.aclose()
    await c.aclose()


async def test_a_read_timeout_ends_the_event_stream_cleanly(
    app, fake_target, container_task_previews
):
    """The agent keeps the stream alive every 15 s; if it goes silent the read times out
    after 60 s and the stream just ends: no error, and the agent's side is closed."""
    seen: dict[str, Any] = {}
    closed = asyncio.Event()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"id: 1\ndata: {}\n\n"
            raise httpx.ReadTimeout("silent")

        async def aclose(self) -> None:
            closed.set()

    class Silent(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen["timeout"] = request.extensions["timeout"]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    async def healthy(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    fake_target.app_factory = lambda env: healthy
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    await app.state.agent_http.aclose()
    app.state.agent_http = httpx.AsyncClient(transport=Silent())
    front = httpx.AsyncClient(transport=StreamingTransport(app), base_url="http://test")
    front.cookies.update(c.cookies)
    async with asyncio.timeout(10):
        r = await front.get(f"/api/projects/{pid}/preview/tasks/t_1/events")
        await closed.wait()
    assert r.status_code == 200 and r.content == b"id: 1\ndata: {}\n\n"
    assert seen["timeout"]["read"] == 60.0
    await front.aclose()
    await c.aclose()


async def test_the_agents_stream_is_closed_when_the_client_never_reads_it():
    closed: list[bool] = []

    class Upstream:
        async def aclose(self) -> None:
            closed.append(True)

    async def never() -> Any:
        yield b"x"

    async def send(message: Any) -> None:
        raise OSError("client went away")

    async def receive() -> Any:
        return {"type": "http.disconnect"}

    response = preview._ClosingStream(never(), Upstream(), media_type="text/event-stream")  # type: ignore[arg-type]
    with contextlib.suppress(Exception):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert closed == [True]


@pytest.mark.parametrize(
    "raw",
    [
        b'{"input": "x", "limits": {"time_minutes": -Infinity}}',
        b'{"input": "x", "limits": {"time_minutes": Infinity}}',
        b'{"input": "x", "limits": {"time_minutes": NaN}}',
    ],
)
async def test_a_non_finite_time_limit_becomes_fifteen(app, stub, raw):
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    await c.post(f"/api/projects/{pid}/preview", json={})
    r = await c.post(
        f"/api/projects/{pid}/preview/tasks",
        content=raw,
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 200, r.text
    assert stub.calls[-1]["body"]["limits"]["time_minutes"] == 15
    await c.aclose()
