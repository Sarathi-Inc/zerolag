"""Try sessions for chat and io agents run inside Zerolag: no image, no container. The session
is the native router's `preview` scope named after its model token, its rows live in Postgres
and go when it ends. The Studio routes and their JSON are unchanged, and a co-editor's
session keeps Level 10's rules (their own session and token, their own limit's refusals, no
owner's runs). Sessions are keyed (project, person), as Level 10 plan 2c keys them."""

# ruff: noqa: F401, F811

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from test_coeditor_access import _coedit
from test_generate_runner import Upstream
from test_runtime_preview import _login, _ready_project, _record, _runtime, _tokens

from agents.native_helpers import (
    _close_native,
    deploy_native,
    public_client,
    settings,
    use_fake_model,
)
from agents.test_router import ASK, TOO_MANY, HeldModel, _until
from zerolag.accounts.models import User
from zerolag.agents.models import NativeConversation, NativeMemory, NativeRun
from zerolag.agents.scope import AgentScope
from zerolag.proxy.limits import OWN_LIMIT_MESSAGE
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, issue_token
from zerolag.runtime import agents, preview
from zerolag.runtime.target import FakeTarget

NO_SECRET = {"detail": "Agents need ZEROLAG_SECRET_KEY set."}
NOT_DEPLOYED = {"detail": "No agent is deployed at this address."}
MEMORY = {"enabled": True, "scope": "user"}


@pytest.fixture
def no_containers(fake_target: FakeTarget, monkeypatch):
    """Any image build or container start fails the test."""

    async def refuse(*args, **kwargs):
        raise AssertionError("a chat or io Try session built an image or started a container")

    monkeypatch.setattr(fake_target, "build", refuse)
    monkeypatch.setattr(fake_target, "run", refuse)


def _name(app, pid: str, person: str) -> str:
    return app.state.previews[(pid, person)].container


async def _rows(app, pid: str, session: str) -> int:
    async with app.state.sessionmaker() as s:
        n = 0
        for model in (NativeRun, NativeConversation, NativeMemory):
            n += await s.scalar(
                select(func.count())
                .select_from(model)
                .where(model.project_id == pid, model.env == "preview", model.session == session)
            )
        return n


async def _cap_spent(app, user_id: str) -> None:
    """The person has spent their whole day's cap."""
    async with app.state.sessionmaker() as s:
        (await s.get(User, user_id)).daily_cap_usd = Decimal("1.00")
        _, dev = await issue_token(s, user_id, "dev", "laptop")
        s.add(
            UsageEvent(
                owner_id=user_id,
                token_id=dev.id,
                model_id="claude-haiku-5-5",
                cost_usd=Decimal("1.00"),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=datetime.now(UTC),
            )
        )
        await s.commit()


async def test_try_chat_native(app, upstream_mock, fake_target, no_containers):
    up = Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, bid = await _ready_project(app, owner)

    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    started = r.json()
    assert started["status"] == "running"
    expires = datetime.fromisoformat(started["expiresAt"])
    assert timedelta(minutes=14) < expires - datetime.now(UTC) <= timedelta(minutes=15)
    assert fake_target.containers == {} and fake_target.images == {}

    [token] = await _tokens(app, owner)
    assert token.revoked_at is None and token.agent_id == (await _runtime(app, pid)).id
    name = AgentScope(pid, "preview", session=token.id).name()
    session = app.state.previews[(pid, owner)]
    assert session.container == name and session.build_id == bid and session.person_id == owner
    key = app.state.preview_keys[(pid, owner)]
    record = await _record(app, pid, owner)
    assert record is not None and record.container == name
    # The same session comes back while it lives.
    again = await c.post(f"/api/projects/{pid}/preview", json={})
    assert again.json() == started and len(await _tokens(app, owner)) == 1

    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "succeeded" and run["output"] == "Sure, what's your order number?"
    assert up.bodies[-1]["model"] == "claude-haiku-5-5"  # through Zerolag's gateway
    got = await c.get(f"/api/projects/{pid}/preview/runs/{run['run_id']}")
    assert got.status_code == 200 and got.json()["id"] == run["run_id"]

    r = await c.post(f"/api/projects/{pid}/preview/conversations", json={})
    assert r.status_code == 201, r.text
    conv = r.json()["conversation_id"]
    base = f"/api/projects/{pid}/preview/conversations/{conv}/messages"
    one = await c.post(base, json={"message": "I want my money back"})
    two = await c.post(base, json={"message": "Order 123 never arrived"})
    assert one.status_code == two.status_code == 200, two.text
    assert two.json()["conversation_id"] == conv
    assert two.json()["output"] == "Sorry about that. I'll look into where it is."
    assert len(up.bodies[-1]["messages"]) == 3  # the first turn came along as history
    missing = await c.post(
        f"/api/projects/{pid}/preview/conversations/conv_nope/messages", json={"message": "hi"}
    )
    assert missing.status_code == 404

    cleared = await c.delete(f"/api/projects/{pid}/preview/memory")
    assert cleared.status_code == 204, cleared.text

    assert await _rows(app, pid, token.id) > 0  # the session's rows, in its own scope
    assert await _rows(app, pid, "") == 0
    for body in (started, run, got.json(), one.json(), two.json()):
        assert key not in str(body)
    await c.aclose()


async def test_try_rows_deleted_on_end(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    [token] = await _tokens(app, owner)
    name = _name(app, pid, owner)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    assert await _rows(app, pid, token.id) > 0
    assert any(k[0] == name for k in app.state.native_apps)

    r = await c.delete(f"/api/projects/{pid}/preview")
    assert r.status_code == 200 and r.json() == {"status": "stopped", "expiresAt": None}
    assert await _rows(app, pid, token.id) == 0
    [token] = await _tokens(app, owner)
    assert token.revoked_at is not None
    assert (pid, owner) not in app.state.previews and (pid, owner) not in app.state.preview_keys
    assert not any(k[0] == name for k in app.state.native_apps)  # its agent app is closed
    assert await _record(app, pid, owner) is None
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409  # start again first
    await c.aclose()


async def test_try_rows_of_a_past_process_go_at_startup(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    [token] = await _tokens(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    # The process goes away (its sessions with it) and starts again.
    app.state.previews.clear()
    app.state.preview_keys.clear()
    await preview.startup(app)
    try:
        assert await _rows(app, pid, token.id) == 0
        assert await _record(app, pid, owner) is None
    finally:
        app.state.preview_reaper.cancel()
    await c.aclose()


async def test_try_refused_without_secret_key(app, upstream_mock, fake_target, no_containers):
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 503 and r.json() == NO_SECRET
    assert await _tokens(app, owner) == []
    assert (pid, owner) not in app.state.previews and (pid, owner) not in app.state.preview_keys
    assert (await c.get(f"/api/projects/{pid}/preview")).json()["status"] == "stopped"
    await c.aclose()


async def test_restart_of_a_chat_session_returns_it(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    session = app.state.previews[(pid, owner)]
    await preview.restart_preview(app, pid, session)  # nothing to restart
    assert app.state.previews[(pid, owner)] is session
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "I want my money back"})
    assert r.status_code == 200, r.text
    await c.aclose()


# --- co-editors (Level 10 plan 2b) -----------------------------------------------------------


async def test_coeditor_try_pays_with_own_token(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _ = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    r = await editor.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    [token] = await _tokens(app, eid)
    assert token.owner_id == eid and token.agent_id == pid
    assert await _tokens(app, oid) == []
    assert (pid, oid) not in app.state.previews  # the co-editor's own session, not the owner's
    assert app.state.previews[(pid, eid)].person_id == eid
    assert app.state.previews[(pid, eid)].container == AgentScope(pid, "preview", token.id).name()
    r = await editor.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
    async with app.state.sessionmaker() as s:
        spent = await s.scalar(
            select(func.count()).select_from(UsageEvent).where(UsageEvent.token_id == token.id)
        )
    assert spent and spent > 0
    # The owner never runs on the co-editor's session.
    assert (await owner.get(f"/api/projects/{pid}/preview")).json()["status"] == "stopped"
    r = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 409
    await owner.aclose()
    await editor.aclose()


async def test_coeditor_try_reads_their_own_limit(app, upstream_mock, no_containers):
    Upstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _ = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    assert (await editor.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    await _cap_spent(app, eid)
    seen = await editor.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert seen.status_code == 200, seen.text
    assert seen.json()["status"] == "failed"
    # The refusal (theirs, on their own token) reads as their own limit: no amount.
    assert seen.json()["error"] == f"The model call failed (429): {OWN_LIMIT_MESSAGE}"
    assert "$" not in seen.text
    # The owner, at their own cap, reads their own amount in their own session.
    await _cap_spent(app, oid)
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    mine = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert "$1.00" in mine.text and OWN_LIMIT_MESSAGE not in mine.text, mine.text
    await owner.aclose()
    await editor.aclose()


async def test_coeditor_404_on_owner_runs(app, upstream_mock):
    Upstream(upstream_mock)
    owner, oid = await _login(app)
    agent = await deploy_native(app, oid)
    async with public_client(app) as pub:
        r = await pub.post(agent.runs, json=ASK, headers=agent.auth)
    assert r.status_code == 200, r.text
    editor, _eid = await _coedit(app, owner, agent.project_id)
    mine = await owner.get(f"/api/projects/{agent.project_id}/runs")
    assert mine.status_code == 200, mine.text
    assert len(mine.json()["runs"]) == 1
    theirs = await editor.get(f"/api/projects/{agent.project_id}/runs")
    assert theirs.status_code == 404
    await owner.aclose()
    await editor.aclose()


# --- the router's preview scopes -------------------------------------------------------------


async def test_router_preview_scope_expired_session_404(app, upstream_mock):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    session, key = app.state.previews[(pid, owner)], app.state.preview_keys[(pid, owner)]
    ok = await agents.call_agent(app, session.container, key, "POST", "/v1/runs", ASK)
    assert ok.status_code == 200, ok.text
    session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    r = await agents.call_agent(app, session.container, key, "POST", "/v1/runs", ASK)
    assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)
    await c.aclose()


async def test_router_preview_scope_other_session_404(app, upstream_mock):
    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    key = app.state.preview_keys[(pid, owner)]
    other = AgentScope(pid, "preview", "not-this-session").name()
    r = await agents.call_agent(app, other, key, "POST", "/v1/runs", ASK)
    assert (r.status_code, r.json()) == (404, NOT_DEPLOYED)
    await c.aclose()


async def test_router_preview_ceiling_counts_the_coeditor(app, settings):
    app.state.settings = settings.model_copy(update={"agent_runs_per_owner_max": 1})
    model = HeldModel()
    use_fake_model(app, model)
    owner, oid = await _login(app)
    pid, _ = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    assert (await editor.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    mine = await deploy_native(app, eid)  # an agent of the co-editor's own
    theirs = await deploy_native(app, oid)  # the owner's
    held = asyncio.create_task(
        editor.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    )
    await _until(lambda: model.waiting == 1)
    async with public_client(app) as pub:
        r = await pub.post(mine.runs, json=ASK, headers=mine.auth)
        assert (r.status_code, r.json()) == (429, TOO_MANY)  # the Try run is the co-editor's
        owners = asyncio.create_task(pub.post(theirs.runs, json=ASK, headers=theirs.auth))
        await _until(lambda: model.waiting == 2)  # the owner's slot is free
        model.release.set()
        assert (await owners).status_code == 200
    r = await held
    assert r.status_code == 200, r.text
    await owner.aclose()
    await editor.aclose()
