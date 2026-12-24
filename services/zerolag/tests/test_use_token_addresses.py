"""Build from your own AI tool, plan 3 task 3: a use token (`zlp_` with `use`) calls a deployed
agent at `/agents/<slug>/…` and an AI employee at `/employees/<slug>/…`, where only the agent's
own key (`zla_`) or the employee's (`zle_`) worked before. The agent's container never sees the
token: the proxy hands it the agent's real key, kept sealed (`agent_key_sealed`)."""

# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select, update
from test_agent_proxy import Agent, agent
from test_assistant_brain import Script
from test_employees import _employee
from test_memory_jobs import FINAL, _owner
from test_outside_a2a import V1, _call, _message
from test_outside_mcp import mcp_running, mcp_session
from test_outside_routes import _assert_public_headers, _new_key, _until
from test_outside_tasks import running_app, settings
from test_runtime_deploy import (
    _no_deploy_outlives_its_test,
    agents,
    bearer,
    deploy_now,
    deployed,
    mcp_through_zerolag,
    public_client,
    ready_project,
)

from zerolag.assistant.runtime import unseal
from zerolag.outside import audit, keys, tokens
from zerolag.outside.models import EmployeeTask, PersonalToken, TokenEvent
from zerolag.proxy.tokens import hash_token
from zerolag.runtime import proxy
from zerolag.runtime.models import AgentRuntime

SLUG = "refund-helper"
RUNS = f"/agents/{SLUG}/v1/runs"
BAD_TOKEN = {"detail": "That token isn't valid."}
REDEPLOY = {"detail": "Redeploy this agent once so tokens can call it."}
NO_SECRET_KEY = {"detail": "Tokens can't call agents until Zerolag has a secret key set."}
NOT_FOUND = {"detail": "That AI employee wasn't found."}


async def _token(app, owner_id: str, project_ids: list[str], **over) -> tuple[PersonalToken, str]:
    args = {
        "name": "Billing backend",
        "permissions": ["use"],
        "all_agents": False,
        "project_ids": project_ids,
        "daily_cap_usd": Decimal("5.00"),
        "confirm_risky": True,
        "expires_at": datetime.now(UTC) + timedelta(days=30),
        **over,
    }
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(db, owner_id, **args)
        await db.commit()
    return token, plaintext


async def _runtime(app, pid: str) -> AgentRuntime:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))


async def _events(app, token_id: str) -> list[tuple[str, str, int, str | None]]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(TokenEvent)
            .where(TokenEvent.token_id == token_id)
            .order_by(TokenEvent.created_at, TokenEvent.id)
        )
        return [(e.call, e.outcome, e.status, e.project_id) for e in rows]


async def _run(pub: httpx.AsyncClient, key: str) -> httpx.Response:
    return await pub.post(RUNS, json={"input": "I want my money back"}, headers=bearer(key))


# --- deployed agents --------------------------------------------------------------------------


async def test_a_use_token_calls_its_agent_and_the_agent_sees_only_its_own_key(
    app, upstream_mock, agents
):
    c, owner, pid, out = await deployed(app, upstream_mock)
    key = out["apiKey"]
    rt = await _runtime(app, pid)
    assert rt.agent_key_sealed and key not in rt.agent_key_sealed
    assert unseal(rt.agent_key_sealed, app.state.settings) == key
    token, plaintext = await _token(app, owner, [pid])

    async with public_client(app) as pub:
        r = await _run(pub, plaintext)
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "Sure, what's your order number?"
        assert (await _run(pub, key)).status_code == 200  # the agent's own key still works
    async with mcp_through_zerolag(app, SLUG, plaintext) as mcp:
        result = await mcp.call_tool("send_message", {"message": "I want my money back"})
    assert not result.is_error

    # What the agent is sent (inside Zerolag, through the native router): its own key,
    # never the token.
    container = Agent()
    real = app.state.native_http
    app.state.native_http = proxy.make_client(httpx.MockTransport(container.handle))
    try:
        async with public_client(app) as pub:
            r = await _run(pub, plaintext)
    finally:
        await app.state.native_http.aclose()
        app.state.native_http = real
    assert r.status_code == 200
    [sent] = container.seen
    assert sent.headers["authorization"] == f"Bearer {key}"
    assert all(plaintext not in v for v in sent.headers.values())
    assert plaintext.encode() not in container.bodies[0]

    events = await _events(app, token.id)
    assert events and set(events) == {("use_agent", "done", 200, pid)}
    async with app.state.sessionmaker() as s:
        assert (await s.get(PersonalToken, token.id)).last_used_at is not None
    await c.aclose()


async def test_a_token_that_cant_use_this_agent_is_401(app, upstream_mock, agents):
    c, owner, pid, _out = await deployed(app, upstream_mock)
    other_pid, _ = await ready_project(app, owner)
    other_agent, other_plain = await _token(app, owner, [other_pid])
    _r, reader = await _token(app, owner, [pid], permissions=["read"])
    _d, deployer = await _token(app, owner, [pid], permissions=["deploy"])
    stranger, _ = await _owner(app, "stranger@example.com")
    _s, strangers = await _token(app, stranger, [], all_agents=True)
    _x, revoked = await _token(app, owner, [pid])
    async with app.state.sessionmaker() as db:
        await tokens.revoke(db, app.state.settings, owner, _x.id)
        await db.commit()

    async with public_client(app) as pub:
        for bad in (other_plain, reader, deployer, strangers, revoked, "zlp_nope"):
            r = await _run(pub, bad)
            assert r.status_code == 401, (bad[:8], r.text)
            assert r.json() == BAD_TOKEN
            assert r.headers["www-authenticate"] == "Bearer"
            assert "sandbox" in r.headers["content-security-policy"]
        # A token in any other shape is refused, never passed on.
        _y, mine = await _token(app, owner, [pid])
        for headers in (
            {"Authorization": f"Token {mine}"},
            [("Authorization", f"Bearer {mine}"), ("Authorization", "Bearer zla_x")],
        ):
            r = await pub.post(RUNS, json={"input": "hi"}, headers=headers)
            assert r.status_code == 401 and r.json() == BAD_TOKEN
        assert await _events(app, _y.id) == []
    # The refusal on another agent is recorded for the token's owner.
    assert await _events(app, other_agent.id) == [("use_agent", "refused", 401, pid)]
    assert await _events(app, _s.id) == [("use_agent", "refused", 401, None)]
    await c.aclose()


async def test_a_use_token_is_refused_on_every_build_and_deploy_call(app, upstream_mock, agents):
    c, owner, pid, _out = await deployed(app, upstream_mock)
    _t, plaintext = await _token(app, owner, [pid])
    h = bearer(plaintext)
    async with public_client(app) as pub:
        for method, path, body in (
            ("POST", "/v1/agents", {"message": "Build me a bot"}),
            ("POST", f"/v1/agents/{pid}/messages", {"message": "Change it"}),
            ("POST", f"/v1/agents/{pid}/deploy", None),
            ("POST", f"/v1/agents/{pid}/undeploy", None),
            ("POST", f"/v1/agents/{pid}/tokens/requests", {"name": "More"}),
            ("GET", f"/v1/agents/{pid}", None),
        ):
            r = await pub.request(method, path, json=body, headers=h)
            assert r.status_code in (403, 404), (path, r.status_code, r.text)
    assert (await _runtime(app, pid)).deployed_status == "running"
    await c.aclose()


async def test_a_deployment_from_before_sealed_keys_asks_for_a_redeploy(
    app, upstream_mock, agents, fake_target
):
    """Keys were sealed only from outside-access plan 3 on, so such a deployment is a
    container: its key lives in the container's environment and its record holds only the
    hash. The redeploy (which moves it inside Zerolag) keeps the key and seals it."""
    from agents.legacy_agents import DB_PATH, runs_db

    c, owner, pid, out = await deployed(app, upstream_mock)
    _t, plaintext = await _token(app, owner, [pid])
    rt = await _runtime(app, pid)
    name = "zl-deployed-refund-helper"
    env = {
        "AGENT_API_KEY": out["apiKey"],
        "MODEL_API_KEY": unseal(rt.agent_token_sealed, app.state.settings),
    }
    labels = {"zerolag.owner": owner, "zerolag.project": pid}
    await fake_target.run(name, "zerolag-agent/refund-helper:x", env, labels, "deployed")
    fake_target.files[name] = {DB_PATH: runs_db()}
    async with app.state.sessionmaker() as s:
        await s.execute(
            update(AgentRuntime)
            .where(AgentRuntime.project_id == pid)
            .values(
                agent_key_sealed=None,
                agent_token_sealed=None,
                deployed_container=name,
                legacy_copied_at=None,  # its history is still in the container
            )
        )
        await s.commit()
    async with public_client(app) as pub:
        r = await _run(pub, plaintext)
        assert r.status_code == 409 and r.json() == REDEPLOY
        assert (await _run(pub, out["apiKey"])).status_code == 200  # the key is unaffected
    # A redeploy (keeping the key) seals it.
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running"
    assert unseal((await _runtime(app, pid)).agent_key_sealed, app.state.settings) == out["apiKey"]
    async with public_client(app) as pub:
        assert (await _run(pub, plaintext)).status_code == 200
    await c.aclose()


async def test_a_rotated_key_and_a_redeploy_after_undeploy_keep_tokens_working(
    app, upstream_mock, agents
):
    c, owner, pid, out = await deployed(app, upstream_mock)
    _t, plaintext = await _token(app, owner, [pid])

    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200 and shown["status"] == "running"
    rotated = r.json()["apiKey"]
    assert rotated != out["apiKey"]
    rt = await _runtime(app, pid)
    assert unseal(rt.agent_key_sealed, app.state.settings) == rotated
    assert rt.agent_key_hash == hash_token(rotated)
    async with public_client(app) as pub:
        assert (await _run(pub, plaintext)).status_code == 200
        assert (await _run(pub, out["apiKey"])).status_code == 401  # the old key is gone

    r = await c.post(f"/api/projects/{pid}/undeploy", json={})
    assert r.status_code == 200, r.text
    rt = await _runtime(app, pid)
    assert rt.agent_key_sealed is None and rt.agent_key_hash is None
    async with public_client(app) as pub:
        assert (await _run(pub, plaintext)).status_code == 404  # nothing deployed

    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running"
    fresh = r.json()["apiKey"]
    assert unseal((await _runtime(app, pid)).agent_key_sealed, app.state.settings) == fresh
    async with public_client(app) as pub:
        assert (await _run(pub, plaintext)).status_code == 200
    await c.aclose()


async def test_a_failed_redeploy_keeps_the_running_key_sealed(
    app, upstream_mock, agents, fake_target, monkeypatch
):
    """A rotation that fails before it goes live leaves the agent serving, with its own key:
    the sealed key goes back to it as the hash does."""
    from zerolag.runtime import deploy

    c, owner, pid, out = await deployed(app, upstream_mock)
    _t, plaintext = await _token(app, owner, [pid])

    async def fail(*_a, **_k):
        raise RuntimeError("no token today")

    monkeypatch.setattr(deploy, "_agent_token", fail)
    r, shown = await deploy_now(app, c, pid, {"rotateKey": True})
    assert r.status_code == 200
    assert shown["status"] == "running"
    rt = await _runtime(app, pid)
    assert rt.agent_key_hash == hash_token(out["apiKey"])
    assert unseal(rt.agent_key_sealed, app.state.settings) == out["apiKey"]
    async with public_client(app) as pub:
        assert (await _run(pub, plaintext)).status_code == 200
    await c.aclose()


# --- AI employees -----------------------------------------------------------------------------


async def _outside_employee(app, owner: str):
    employee = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner, employee.project_id, app.state.settings)
        await db.commit()
        return await keys.owned_employee(db, owner, employee.project_id)


async def _task(app, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as s:
        return await s.get(EmployeeTask, task_id)


async def test_a_use_token_hands_an_employee_tasks_over_rest(client, running_app):
    app = running_app
    owner, _ = await _owner(app)
    employee = await _outside_employee(app, owner)
    _key, key_plain = await _new_key(app, employee)
    token, plaintext = await _token(app, owner, [employee.project_id])
    base = f"/employees/{employee.slug}"
    h = bearer(plaintext)
    Script(app, [FINAL], [FINAL])

    r = await client.post(f"{base}/v1/tasks", json={"input": "Sort the new leads."}, headers=h)
    assert r.status_code == 202, r.text
    _assert_public_headers(r)
    task_id = r.json()["id"]
    row = await _task(app, task_id)
    assert (row.token_id, row.key_id, row.employee_id) == (token.id, None, employee.id)
    done = await _until(client, f"{base}/v1/tasks/{task_id}", h, "succeeded")
    assert done["result"] == {"text": "Done.", "data": None}

    # The key's tasks and the token's are each their own.
    key_task = (
        await client.post(f"{base}/v1/tasks", json={"input": "Other."}, headers=bearer(key_plain))
    ).json()["id"]
    listed = (await client.get(f"{base}/v1/tasks", headers=h)).json()
    assert [t["id"] for t in listed["tasks"]] == [task_id]
    assert (await client.get(f"{base}/v1/tasks/{key_task}", headers=h)).status_code == 404
    r = await client.get(f"{base}/v1/tasks/{task_id}", headers=bearer(key_plain))
    assert r.status_code == 404
    await _until(client, f"{base}/v1/tasks/{key_task}", bearer(key_plain), "succeeded")

    r = await client.post(f"{base}/v1/tasks/{task_id}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "succeeded"
    # A token sends no webhook.
    r = await client.post(
        f"{base}/v1/tasks",
        json={"input": "x", "webhook_url": "https://example.com/hook"},
        headers=h,
    )
    assert r.status_code == 400

    calls = [(c, o, s, p) for c, o, s, p in await _events(app, token.id)]
    assert ("ask_employee", "done", 202, employee.project_id) in calls
    assert ("get_task", "done", 200, employee.project_id) in calls
    assert ("list_tasks", "done", 200, employee.project_id) in calls
    assert ("cancel_task", "done", 200, employee.project_id) in calls
    assert ("ask_employee", "refused", 400, employee.project_id) in calls


async def test_a_use_token_hands_an_employee_tasks_over_mcp(client, running_app, mcp_running):
    app = running_app
    owner, _ = await _owner(app)
    employee = await _outside_employee(app, owner)
    token, plaintext = await _token(app, owner, [employee.project_id])
    Script(app, [FINAL])
    async with mcp_session(app, employee, plaintext) as mcp:
        started = await mcp.call_tool("start_task", {"input": "Sort the new leads."})
        assert not started.is_error, started.content
        task_id = started.structured_content["task_id"]
        got = await mcp.call_tool("get_task", {"task_id": task_id})
        assert not got.is_error
    row = await _task(app, task_id)
    assert (row.token_id, row.key_id) == (token.id, None)
    calls = await _events(app, token.id)
    assert ("ask_employee", "done", 200, employee.project_id) in calls
    assert ("get_task", "done", 200, employee.project_id) in calls


async def test_employee_address_refuses_tokens_without_use_or_reach_or_outside_access(
    client, running_app
):
    app = running_app
    owner, _ = await _owner(app)
    employee = await _outside_employee(app, owner)
    other = await _outside_employee(app, owner)
    _a, other_plain = await _token(app, owner, [other.project_id])
    _b, reader = await _token(app, owner, [employee.project_id], permissions=["read"])
    _c, delegate = await _token(app, owner, [], all_agents=True, permissions=["delegate"])
    _d, mine = await _token(app, owner, [employee.project_id])
    base = f"/employees/{employee.slug}"
    body = {"input": "Sort the new leads."}
    for bad in (other_plain, reader, delegate, "zlp_nope"):
        r = await client.post(f"{base}/v1/tasks", json=body, headers=bearer(bad))
        assert r.status_code == 401 and r.json() == BAD_TOKEN, r.text
        assert r.headers["www-authenticate"] == "Bearer"

    async with app.state.sessionmaker() as db:
        await keys.disable(db, owner, employee.project_id, app.state.settings)
        await db.commit()
    r = await client.post(f"{base}/v1/tasks", json=body, headers=bearer(mine))
    assert r.status_code == 404 and r.json() == NOT_FOUND
    r = await client.get(f"{base}/v1/tasks", headers=bearer(mine))
    assert r.status_code == 404


async def test_a_use_token_hands_an_employee_tasks_over_a2a(client, running_app):
    app = running_app
    owner, _ = await _owner(app)
    employee = await _outside_employee(app, owner)
    token, plaintext = await _token(app, owner, [employee.project_id])
    Script(app, [FINAL])
    sent = await _call(client, employee, plaintext, "SendMessage", {"message": _message()}, V1)
    task_id = sent["result"]["task"]["id"]
    row = await _task(app, task_id)
    assert (row.token_id, row.key_id) == (token.id, None)
    got = await _call(client, employee, plaintext, "GetTask", {"id": task_id}, V1)
    assert got["result"]["id"] == task_id
    calls = await _events(app, token.id)
    assert ("ask_employee", "done", 200, employee.project_id) in calls
    assert ("get_task", "done", 200, employee.project_id) in calls


async def test_without_a_secret_key_agents_deploy_and_tokens_are_refused(
    app, upstream_mock, agents, fake_target
):
    """Without a secret key no agent deploys (its key and token are kept sealed), a task agent
    neither since plan 2; one deployed as a container before still serves its own key, and
    tokens can't call it."""
    from pydantic import SecretStr
    from test_runtime_deploy import login, task_containers
    from test_runtime_preview import StubTaskAgent, _ready_task_project

    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await login(app)
    chat, _ = await ready_project(app, owner)
    r = await c.post(f"/api/projects/{chat}/deploy", json={})
    assert r.status_code == 503
    assert r.json() == {"detail": "Agents need ZEROLAG_SECRET_KEY set."}

    fake_target.app_factory = lambda env: StubTaskAgent()
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/deploy", json={})
    assert r.status_code == 503
    assert r.json() == {"detail": "Agents need ZEROLAG_SECRET_KEY set."}
    with task_containers():  # as before plan 2
        r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running", shown
    assert (await _runtime(app, pid)).agent_key_sealed is None
    _t, plaintext = await _token(app, owner, [pid])
    async with public_client(app) as pub:
        assert (await _run(pub, r.json()["apiKey"])).status_code == 200
        r = await _run(pub, plaintext)
        assert r.status_code == 503 and r.json() == NO_SECRET_KEY
    await c.aclose()


async def test_proxied_agent_calls_have_no_per_minute_limit_like_an_agent_key(
    app, upstream_mock, agents, monkeypatch
):
    """A use token calling its agent behaves as the agent's own key: 61 calls in a minute all
    pass, none counts against the token's minute limit, and every one is still audited, on
    one row for the minute ("61 calls")."""
    c, owner, pid, _out = await deployed(app, upstream_mock)
    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    monkeypatch.setattr(audit, "_now", lambda: minute)
    token, plaintext = await _token(app, owner, [pid])
    limit = app.state.settings.outside_requests_per_minute
    assert limit == 60
    await proxy.shutdown(app)
    app.state.proxy_http = proxy.make_client(httpx.MockTransport(Agent().handle))
    try:
        async with public_client(app) as pub:
            statuses = [(await _run(pub, plaintext)).status_code for _ in range(limit + 1)]
    finally:
        await proxy.shutdown(app)
    assert statuses == [200] * (limit + 1)
    assert token.id not in app.state.outside_hits  # the token's /v1 and /mcp minute untouched
    assert await _events(app, token.id) == [("use_agent", "done", 200, pid)]
    async with app.state.sessionmaker() as s:
        [event] = await s.scalars(select(TokenEvent).where(TokenEvent.token_id == token.id))
    assert event.detail == f"{limit + 1} calls"
    await c.aclose()


async def test_only_a_credential_starting_zlp_is_taken_for_a_token(app, agent):
    """An agent key that merely holds "zlp_" goes on to the agent untouched; a token in any
    shape other than one `Bearer zlp_…` is refused and never passed on."""
    async with public_client(app) as pub:
        for value in ("Bearer zla_abczlp_def", "Bearer zlp", "Basic zla_zlp_"):
            r = await pub.get("/agents/echo/v1/runs", headers={"Authorization": value})
            assert r.status_code == 200, (value, r.text)
        assert [req.headers["authorization"] for req in agent.seen] == [
            "Bearer zla_abczlp_def",
            "Bearer zlp",
            "Basic zla_zlp_",
        ]
        for headers in (
            {"Authorization": "zlp_bare"},
            {"Authorization": "Token zlp_x"},
            {"Authorization": "bearer  zlp_x"},  # lower case, extra space: still a token
            [("Authorization", "Bearer zla_x"), ("Authorization", "Bearer zlp_x")],
        ):
            r = await pub.get("/agents/echo/v1/runs", headers=headers)
            assert r.status_code == 401 and r.json() == BAD_TOKEN, headers
    assert len(agent.seen) == 3
