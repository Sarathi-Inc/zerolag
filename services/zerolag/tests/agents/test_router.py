"""The native router: one in-process ASGI app serves every chat and io agent running inside
Zerolag, reached through the public proxy (`/agents/<slug>/…`), the target wrapper and the
two agent-call helpers, with the load ceilings on model-running requests."""

# ruff: noqa: F401, F811

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from test_generate_runner import Upstream

from agents.fakes import MODEL_URL, FakeModel
from agents.native_helpers import (
    _close_native,
    add_build,
    deploy_native,
    new_owner,
    public_client,
    settings,
    use_fake_model,
)
from zerolag.agents import router as native_router
from zerolag.agents.scope import AgentScope
from zerolag.agents.target import NativeAwareTarget
from zerolag.builder.models import Project
from zerolag.outside import tokens
from zerolag.outside.models import TokenEvent
from zerolag.runtime import agents
from zerolag.runtime.models import AgentRuntime

NOT_DEPLOYED = {"detail": "No agent is deployed at this address."}
REDEPLOY = {"detail": "Redeploy this agent to use it."}
TOO_MANY = {"detail": "Too many agent runs are going at once. Try again in a moment."}
ASK = {"input": "I want my money back"}
PW = "correct-horse-battery"


class HeldModel(FakeModel):
    """A fake model whose calls wait for `release` (all of them, or those whose system
    prompt holds `only`)."""

    def __init__(self, only: str | None = None) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.waiting = 0
        self.only = only

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        if self.only is None or self.only.encode() in request.content:
            self.waiting += 1
            try:
                await self.release.wait()
            finally:
                self.waiting -= 1
        return await super().handler(request)


async def _until(check, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.01)


# --- the public proxy -----------------------------------------------------------------------


async def test_proxy_reaches_native_agent(app, upstream_mock):
    upstream = Upstream(upstream_mock)  # Zerolag's gateway answers the agent's model calls
    agent = await deploy_native(app)
    async with public_client(app) as pub:
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "succeeded", body
        assert body["output"]
        assert "conversation_id" in body  # a chat agent's shape
        assert len(upstream.bodies) == 1  # through the gateway, with the agent's own token
        assert r.headers["content-security-policy"].startswith("sandbox")  # proxy rules hold
        assert r.headers["cache-control"] == "private, no-store"

        wrong = await pub.post(agent.runs, json=ASK, headers={"Authorization": "Bearer zla_no"})
        assert wrong.status_code == 401
        assert wrong.json() == {
            "detail": "Send your agent API key as 'Authorization: Bearer <key>'."
        }
        assert wrong.headers["www-authenticate"] == "Bearer"
        assert (await pub.post(agent.runs, json=ASK)).status_code == 401

        health = await pub.get(f"/agents/{agent.slug}/health")
        assert health.status_code == 200 and health.json() == {"status": "ok"}
        card = await pub.get(f"/agents/{agent.slug}/.well-known/agent-card.json")
        assert card.status_code == 200
        assert card.json()["url"] == f"http://localhost:8000/agents/{agent.slug}/a2a"

        listed = await pub.get(agent.runs, headers=agent.auth)
        assert [run["id"] for run in listed.json()["runs"]] == [body["run_id"]]


async def test_use_token_reaches_native_agent(app, upstream_mock):
    Upstream(upstream_mock)
    agent = await deploy_native(app)
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(
            db,
            agent.owner_id,
            name="Billing backend",
            permissions=["use"],
            all_agents=False,
            project_ids=[agent.project_id],
            daily_cap_usd=Decimal("5.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    async with public_client(app) as pub:
        r = await pub.post(agent.runs, json=ASK, headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "succeeded"
    async with app.state.sessionmaker() as s:
        events = (
            await s.execute(
                select(
                    TokenEvent.call, TokenEvent.outcome, TokenEvent.status, TokenEvent.project_id
                ).where(TokenEvent.token_id == token.id)
            )
        ).all()
    assert {tuple(e) for e in events} == {("use_agent", "done", 200, agent.project_id)}


async def test_unknown_scope_404(app):
    http = app.state.native_http  # the router, as every internal reader reaches it
    for path in (
        "/native/nope/deployed//v1/runs",
        "/native/nope/preview/sess/v1/runs",
        "/native/nope/check/sess/v1/runs",
        "/native/nope/elsewhere/x/v1/runs",
        "/somewhere/else",
    ):
        r = await http.post(path, json=ASK, headers={"Authorization": "Bearer zla_x"})
        assert (r.status_code, r.json()) == (404, NOT_DEPLOYED), path


async def test_stopped_agent_404(app):
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)
    async with public_client(app) as pub:
        assert (await pub.post(agent.runs, json=ASK, headers=agent.auth)).status_code == 200
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.id == agent.runtime_id)
                .values(deployed_status="stopped")
            )
            await s.commit()
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)
    # Nothing internal reaches it either.
    r = await agents.call_agent(app, agent.name, agent.key, "POST", "/v1/runs", ASK)
    assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)
    assert await app.state.target.status(agent.name) == "missing"


async def test_deleted_project_404(app):
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)
    async with public_client(app) as pub:
        assert (await pub.post(agent.runs, json=ASK, headers=agent.auth)).status_code == 200
        async with app.state.sessionmaker() as s:
            await s.execute(delete(Project).where(Project.id == agent.project_id))
            await s.commit()
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)
    r = await agents.call_agent(app, agent.name, agent.key, "GET", "/v1/runs")
    assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)


async def test_unreadable_seal_409(app):
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.id == agent.runtime_id)
            .values(agent_token_sealed="gAAAA-sealed-with-another-key", agent_key_sealed="junk")
        )
        await s.commit()
    async with public_client(app) as pub:
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
    assert (r.status_code, r.json()) == (409, REDEPLOY)
    # Readers see an empty state, never a 500: no key can be read back.
    assert await app.state.target.env(agent.name) == {}


async def test_redeploy_mid_request(app):
    model = HeldModel(only="Build A")
    use_fake_model(app, model)
    agent = await deploy_native(app, prompt="Build A answers.\n")
    async with public_client(app) as pub:
        held = asyncio.create_task(pub.post(agent.runs, json=ASK, headers=agent.auth))
        await _until(lambda: model.waiting == 1)
        build_b = await add_build(app, agent.project_id, agent.owner_id, "Build B answers.\n")
        async with app.state.sessionmaker() as s:
            await s.execute(
                update(AgentRuntime)
                .where(AgentRuntime.id == agent.runtime_id)
                .values(deployed_build_id=build_b)
            )
            await s.commit()
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert r.status_code == 200 and r.json()["status"] == "succeeded"
        assert not held.done()
        model.release.set()
        first = await held
    assert first.status_code == 200 and first.json()["status"] == "succeeded"
    systems = [req["body"]["system"] for req in model.requests]
    flat = [s if isinstance(s, str) else "".join(b["text"] for b in s) for s in systems]
    assert flat[0].startswith("Build B") and flat[1].startswith("Build A")
    # The old build's app is closed once its last request is done; B's stays.
    await _until(lambda: [k[1] for k in app.state.native_apps] == [build_b])


async def test_activity_reads_native_runs(app):
    use_fake_model(app, FakeModel())
    studio = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await studio.post("/api/auth/signup", json={"email": "own@x.io", "password": PW})
    assert r.status_code == 201
    owner = (await studio.get("/api/auth/me")).json()["id"]
    agent = await deploy_native(app, owner)
    async with public_client(app) as pub:
        made = (await pub.post(agent.runs, json=ASK, headers=agent.auth)).json()
    try:
        page = (await studio.get(f"/api/projects/{agent.project_id}/runs")).json()
    finally:
        await studio.aclose()
    assert page["source"] == "deployed", page
    assert [run["id"] for run in page["runs"]] == [made["run_id"]]
    assert page["runs"][0]["input"] == ASK["input"]


async def test_target_wrapper(app, fake_target):
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)
    target = app.state.target
    assert isinstance(target, NativeAwareTarget) and target.inner is fake_target
    assert await target.status(agent.name) == "running"
    assert await target.url(agent.name) == f"http://native.zerolag.internal/{agent.name}"
    assert await target.env(agent.name) == {
        "AGENT_API_KEY": agent.key,
        "MODEL_API_KEY": agent.token,
    }
    for gone in ("stop", "remove"):
        await getattr(target, gone)(agent.name)  # no-ops: nothing to stop
    assert await target.status(agent.name) == "running"
    assert await target.status("zl-deployed-other") == "missing"  # delegated
    assert await target.status(AgentScope("nope", "check", "x").name()) == "missing"


# --- the ceilings ---------------------------------------------------------------------------


async def test_owner_ceiling_429(app, settings):
    app.state.settings = settings.model_copy(update={"agent_runs_per_owner_max": 2})
    model = HeldModel()
    use_fake_model(app, model)
    owner = await new_owner(app)
    one, two = await deploy_native(app, owner), await deploy_native(app, owner)
    other = await deploy_native(app)
    async with public_client(app) as pub:
        held = [asyncio.create_task(pub.post(a.runs, json=ASK, headers=a.auth)) for a in (one, two)]
        await _until(lambda: model.waiting == 2)
        r = await pub.post(one.runs, json=ASK, headers=one.auth)
        assert (r.status_code, r.json()) == (429, TOO_MANY)
        # Reads never count; another owner still runs.
        assert (await pub.get(one.runs, headers=one.auth)).status_code == 200
        other_run = asyncio.create_task(pub.post(other.runs, json=ASK, headers=other.auth))
        await _until(lambda: model.waiting == 3)
        model.release.set()
        for t in [*held, other_run]:
            assert (await t).status_code == 200
        # A slot is given back once its run ends.
        assert (await pub.post(one.runs, json=ASK, headers=one.auth)).status_code == 200


async def test_global_ceiling_429(app, settings):
    app.state.settings = settings.model_copy(update={"agent_runs_max": 2})
    model = HeldModel()
    use_fake_model(app, model)
    agents_ = [await deploy_native(app) for _ in range(3)]
    async with public_client(app) as pub:
        held = [
            asyncio.create_task(pub.post(a.runs, json=ASK, headers=a.auth)) for a in agents_[:2]
        ]
        await _until(lambda: model.waiting == 2)
        last = agents_[2]
        for path, body in (
            (last.runs, ASK),
            (f"/agents/{last.slug}/v1/conversations/c1/messages", {"message": "hi"}),
            (f"/agents/{last.slug}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        ):
            r = await pub.post(path, json=body, headers=last.auth)
            assert (r.status_code, r.json()) == (429, TOO_MANY), path
        # An A2A message's run counts in its executor: the same sentence, as JSON-RPC.
        r = await pub.post(f"/agents/{last.slug}/a2a", json=_a2a("hi"), headers=last.auth)
        assert r.json()["error"]["message"] == TOO_MANY["detail"], r.text
        model.release.set()
        for t in held:
            assert (await t).status_code == 200


async def test_check_scopes_are_exempt_and_registered_only(app, settings):
    """A build check's agent is served only when registered in `native_checks`, and never
    counts against the ceilings."""
    app.state.settings = settings.model_copy(update={"agent_runs_max": 0})
    seen: list[str] = []

    async def check_app(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    name = AgentScope("p1", "check", "run1").name()
    app.state.native_checks[name] = check_app
    r = await agents.call_agent(app, name, "k", "POST", "/v1/runs", ASK)
    assert r.status_code == 200 and seen == ["/v1/runs"]
    assert await app.state.target.status(name) == "running"
    del app.state.native_checks[name]
    assert await app.state.target.status(name) == "missing"


async def test_wrong_key_at_ceiling_is_401(app, settings):
    """At the ceiling a caller without the agent's key still gets the agent's own 401."""
    app.state.settings = settings.model_copy(update={"agent_runs_per_owner_max": 1})
    model = HeldModel()
    use_fake_model(app, model)
    agent = await deploy_native(app)
    async with public_client(app) as pub:
        held = asyncio.create_task(pub.post(agent.runs, json=ASK, headers=agent.auth))
        await _until(lambda: model.waiting == 1)
        for headers in ({"Authorization": "Bearer zla_wrong"}, {}, {"Authorization": "zla_x"}):
            r = await pub.post(agent.runs, json=ASK, headers=headers)
            assert r.status_code == 401, (headers, r.text)
            assert r.json() == {
                "detail": "Send your agent API key as 'Authorization: Bearer <key>'."
            }
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert (r.status_code, r.json()) == (429, TOO_MANY)
        model.release.set()
        assert (await held).status_code == 200
    assert app.state.native_runs.total == 0 and app.state.native_runs.owners == {}


# --- failures -------------------------------------------------------------------------------


NOT_RUNNING = {"detail": "This agent isn't running right now."}


async def test_unexpected_error_is_plain_503(app, monkeypatch):
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)

    async def broken(*args, **kwargs):
        raise RuntimeError("database down: postgresql://zerolag:secret@db")

    async with public_client(app) as pub:
        with monkeypatch.context() as m:
            m.setattr(native_router, "resolve", broken)
            r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert (r.status_code, r.json()) == (503, NOT_RUNNING)
        assert "secret" not in r.text

        # An agent app whose lifespan won't start: the same sentence, nothing cached.
        real = native_router.create_agent_app

        def no_start(*args, **kwargs):
            agent_app = real(*args, **kwargs)

            @asynccontextmanager
            async def failing(_app):
                raise RuntimeError("the MCP session manager wouldn't start")
                yield

            agent_app.router.lifespan_context = failing
            return agent_app

        with monkeypatch.context() as m:
            m.setattr(native_router, "create_agent_app", no_start)
            r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
        assert (r.status_code, r.json()) == (503, NOT_RUNNING)
        assert app.state.native_apps == {}
        assert app.state.native_runs.total == 0

        # The agent answers normally again afterwards.
        assert (await pub.post(agent.runs, json=ASK, headers=agent.auth)).status_code == 200


async def test_cancelled_creator_closes_lifespan(app, monkeypatch):
    """A request cancelled while its agent app is still starting leaves no lifespan open."""
    use_fake_model(app, FakeModel())
    agent = await deploy_native(app)
    entered, gate, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real = native_router.create_agent_app

    def slow(*args, **kwargs):
        agent_app = real(*args, **kwargs)

        @asynccontextmanager
        async def lifespan(_app):
            entered.set()
            await gate.wait()
            try:
                yield
            finally:
                exited.set()

        agent_app.router.lifespan_context = lifespan
        return agent_app

    monkeypatch.setattr(native_router, "create_agent_app", slow)
    call = asyncio.create_task(
        agents.call_agent(app, agent.name, agent.key, "POST", "/v1/runs", ASK)
    )
    await asyncio.wait_for(entered.wait(), 5)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    gate.set()
    await asyncio.wait_for(exited.wait(), 5)  # the lifespan ended on its own
    assert app.state.native_apps == {}
    assert app.state.native_runs.total == 0


async def test_close_reraises_cancellation():
    """Closing an app passes on a cancellation of the closer; the lifespan still ends."""
    gate, exited = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await gate.wait()
            exited.set()

    entry = await native_router._open_app(FastAPI(lifespan=lifespan))
    closer = asyncio.create_task(native_router._close(entry))
    await asyncio.sleep(0.01)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    gate.set()
    await asyncio.wait_for(exited.wait(), 5)
    await entry.task


# --- A2A runs hold a slot for their whole life -------------------------------------------


def _a2a(text: str, **configuration) -> dict:
    from agents.fakes import a2a_message

    body = a2a_message(text)
    if configuration:
        body["params"]["configuration"] = configuration
    return body


@pytest.mark.parametrize(
    "configuration",
    [{"blocking": False}, {"returnImmediately": True}],
    ids=["v0.3-non-blocking", "v1.0-return-immediately"],
)
async def test_a2a_non_blocking_send_holds_a_slot_until_its_run_ends(app, settings, configuration):
    model = HeldModel()
    use_fake_model(app, model)
    agent = await deploy_native(app)
    runs = app.state.native_runs
    async with public_client(app) as pub:
        sent = asyncio.create_task(
            pub.post(
                f"/agents/{agent.slug}/a2a", json=_a2a("hi", **configuration), headers=agent.auth
            )
        )
        await _until(lambda: model.waiting == 1)
        assert runs.total == 1 and runs.owners == {agent.owner_id: 1}
        model.release.set()
        r = await sent
    assert r.status_code == 200 and "result" in r.json(), r.text
    await _until(lambda: runs.total == 0)


async def test_a2a_run_keeps_its_slot_when_the_caller_goes(app, settings):
    """The caller disconnects mid-run: the SDK goes on running the message, and its slot is
    held until the run ends."""
    model = HeldModel()
    use_fake_model(app, model)
    agent = await deploy_native(app)
    runs = app.state.native_runs
    async with public_client(app) as pub:
        sent = asyncio.create_task(
            pub.post(f"/agents/{agent.slug}/a2a", json=_a2a("hi"), headers=agent.auth)
        )
        await _until(lambda: model.waiting == 1)
        sent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sent
        await asyncio.sleep(0.05)
        assert model.waiting == 1  # the run outlived its request
        assert runs.total == 1  # and still holds its slot
        model.release.set()
    await _until(lambda: runs.total == 0 and model.waiting == 0)


async def test_a2a_over_the_ceiling_is_a_json_rpc_error(app, settings):
    app.state.settings = settings.model_copy(update={"agent_runs_per_owner_max": 1})
    model = HeldModel()
    use_fake_model(app, model)
    agent = await deploy_native(app)
    async with public_client(app) as pub:
        held = asyncio.create_task(pub.post(agent.runs, json=ASK, headers=agent.auth))
        await _until(lambda: model.waiting == 1)
        r = await pub.post(f"/agents/{agent.slug}/a2a", json=_a2a("hi"), headers=agent.auth)
        assert r.status_code == 200, r.text
        assert r.json()["error"]["message"] == TOO_MANY["detail"]
        model.release.set()
        assert (await held).status_code == 200
    assert app.state.native_runs.total == 0
    assert len(model.requests) == 1  # the refused message never reached the model


async def test_a2a_blocking_send_counts_once(app, settings):
    """A blocking send at a per-owner ceiling of 1 runs: it takes one slot, not two."""
    app.state.settings = settings.model_copy(update={"agent_runs_per_owner_max": 1})
    model = HeldModel()
    use_fake_model(app, model)
    agent = await deploy_native(app)
    runs = app.state.native_runs
    async with public_client(app) as pub:
        sent = asyncio.create_task(
            pub.post(f"/agents/{agent.slug}/a2a", json=_a2a("hi"), headers=agent.auth)
        )
        await _until(lambda: model.waiting == 1)
        assert runs.total == 1
        model.release.set()
        r = await sent
    assert r.status_code == 200 and "result" in r.json(), r.text
    assert runs.total == 0


async def test_a_build_that_cant_be_read_isnt_a_task_agent(app, monkeypatch, caplog):
    """Any failure to read the build (not only a bad file: a database away, say) falls
    through to "not a task agent", logged without the key or the token; the app's own
    lookup answers next."""
    from zerolag.agents import config as agent_config

    async def broken(app, build_id):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(agent_config, "for_build", broken)
    r = native_router.Resolved(
        AgentScope("p", "deployed"), "u", "b1", key_hash="secret-hash", model_token="zlt_secret"
    )
    assert await native_router._is_task_agent(app, r) is False
    assert "zlt_secret" not in caplog.text and "secret-hash" not in caplog.text
