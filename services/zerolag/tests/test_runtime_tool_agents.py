"""Tool agents on Zerolag: test sessions and deploys issue tokens that carry the build's
own tool list, and the agent calls the tool gateway with it.

A test session's "container" is a stand-in agent (test_generate_runner.STUB_MAIN) that calls
tools through the gateway exactly as the template's gateway adapter does (pointed there by
ZEROLAG_TOOLS_URL). A deployed chat agent runs inside Zerolag (the native router), its model
scripted by `ScriptUpstream`, its tool calls going to the same gateway in-process. These tests
pin Zerolag's side: which tools a token may call, and what the gateway answers."""

import copy
import json
from typing import Any

import httpx
import httpx2
import pytest
from sqlalchemy import select
from test_generate_runner import CASES, PRD, search_http, stub_package
from test_runtime_deploy import (  # noqa: F401 - fixtures
    _close_native,
    bearer,
    deploy_now,
    login,
    opened,
    public_client,
    runtime,
    settings,
    settle_all,
)

from zerolag.builder.client import BASE_URL
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.runner import InProcessAgent
from zerolag.generate.templates import render
from zerolag.proxy.tokens import ModelToken, hash_token
from zerolag.runtime.target import FakeTarget

NAME = "zl-deployed-refund-helper"
SCRIPT = {
    "what is 6*7": {"calls": [["calculator", {"expression": "6*7"}]], "output": "42"},
    "search for news": {
        "calls": [["web_search", {"query": "news"}]],
        "output": "I couldn't search the web, sorry.",
    },
}


@pytest.fixture
async def stub_agents(app, fake_target: FakeTarget):
    gateway = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)
    files = stub_package(SCRIPT)
    made: list[InProcessAgent] = []

    def factory(env: dict[str, str]) -> InProcessAgent:
        made.append(InProcessAgent(files, env, http_client=gateway))
        return made[-1]

    fake_target.app_factory = factory
    app.state.tools_http = search_http()
    yield made
    await settle_all(app)
    for a in made:
        await a.aclose()
    await gateway.aclose()


def _files(prd: PrdView, stub: bool) -> dict[str, str]:
    """The stand-in agent (a test session's container), or the rendered package a deployed
    agent runs inside Zerolag."""
    if stub:
        return stub_package(SCRIPT)
    return render(prd, {"prompt.md": "You help.\n", "tests/cases.yaml": CASES})


async def tool_project(app, owner_id: str, tools: list[str], stub: bool = False) -> tuple[str, str]:
    """A ready project whose plan (and so its build) has `tools`."""
    prd = PrdView.model_validate({**copy.deepcopy(PRD), "tools": tools})
    data = prd.model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=data["name"], prompt="A bot", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        b = Build(project_id=p.id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(b)
        await s.flush()
        files = _files(prd, stub)
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()
        return p.id, b.id


async def new_build(app, pid: str, owner_id: str, version: int, tools: list[str]) -> None:
    prd = PrdView.model_validate({**copy.deepcopy(PRD), "tools": tools, "version": version})
    data = prd.model_dump(by_alias=True, mode="json")
    async with app.state.sessionmaker() as s:
        s.add(PrdVersion(project_id=pid, owner_id=owner_id, version=version, data=data))
        b = Build(project_id=pid, owner_id=owner_id, prd_version=version, status="ready")
        s.add(b)
        await s.flush()
        files = _files(prd, stub=False)
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
        await s.commit()


class ScriptUpstream:
    """A deployed agent's model, following SCRIPT: for an input it asks for the script's tool
    call, then answers with the script's output once the tool result is back."""

    def __init__(self, upstream_mock) -> None:
        self.bodies: list[dict] = []
        upstream_mock.handler = self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        first = body["messages"][0]["content"]
        text = first if isinstance(first, str) else json.dumps(first)
        step = next(v for k, v in SCRIPT.items() if k in text)
        last = body["messages"][-1]["content"]
        answered = isinstance(last, list) and any(b.get("type") == "tool_result" for b in last)
        name, args = step["calls"][0]
        content = (
            [{"type": "text", "text": step["output"]}]
            if answered
            else [{"type": "tool_use", "id": "toolu_1", "name": name, "input": args}]
        )
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": "end_turn" if answered else "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )


async def tokens(app, owner_id: str, purpose: str) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(ModelToken)
            .where(ModelToken.owner_id == owner_id, ModelToken.purpose == purpose)
            .order_by(ModelToken.created_at)
        )
        return list(rows)


async def run(app, key: str, text: str) -> dict[str, Any]:
    async with public_client(app) as pub:
        r = await pub.post(
            "/agents/refund-helper/v1/runs", json={"input": text}, headers=bearer(key)
        )
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_test_session_token_carries_the_builds_tools(app, upstream_mock, fake_target):
    ScriptUpstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await tool_project(app, owner, ["calculator", "web_search"])
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    assert fake_target.containers == {}  # served inside Zerolag: tools through its gateway
    [token] = await tokens(app, owner, "preview")
    assert token.tools == ["calculator", "web_search"]
    r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "what is 6*7"})
    assert r.status_code == 200, r.text
    assert r.json()["output"] == "42"
    [call] = r.json()["tool_calls"]
    assert (call["name"], call["ok"], call.get("error"), call["urls"]) == (
        "calculator",
        True,
        None,
        [],
    )
    await c.aclose()


async def test_a_deploy_token_carries_the_builds_tools(app, upstream_mock, fake_target):
    ScriptUpstream(upstream_mock)
    c, owner = await login(app)
    pid, _ = await tool_project(app, owner, ["calculator"])
    r, shown = await deploy_now(app, c, pid)
    assert r.status_code == 200 and shown["status"] == "running", shown
    assert fake_target.containers == {}  # served inside Zerolag
    [token] = await tokens(app, owner, "agent")
    assert token.tools == ["calculator"]
    out = await run(app, r.json()["apiKey"], "what is 6*7")
    assert out["output"] == "42"
    assert [(t["name"], t["ok"]) for t in out["tool_calls"]] == [("calculator", True)]
    await c.aclose()


async def test_the_tools_url_is_a_setting(app, fake_target):
    """A task agent's container (the deploy path from before plan 2) is pointed at the
    gateway by ZEROLAG_TOOLS_URL."""
    from test_runtime_deploy import task_containers
    from test_runtime_preview import StubTaskAgent, _ready_task_project

    fake_target.app_factory = lambda env: StubTaskAgent()
    app.state.settings = app.state.settings.model_copy(
        update={"agent_tools_url": "http://zerolag-api:9000"}
    )
    c, owner = await login(app)
    pid, _ = await _ready_task_project(app, owner)
    with task_containers():
        await deploy_now(app, c, pid)
    assert fake_target.containers[NAME].env["ZEROLAG_TOOLS_URL"] == "http://zerolag-api:9000"
    await c.aclose()


async def test_deployed_calculator_agent_calling_web_search_gets_a_tool_error(
    app, upstream_mock, fake_target
):
    """Review focus 3: the token carries the build's list, so the gateway refuses (403) a
    tool outside it; the agent offers only its own tools, so it refuses web_search itself
    with a tool error, and its run still completes."""
    ScriptUpstream(upstream_mock)
    app.state.tools_http = search_http()
    c, owner = await login(app)
    pid, _ = await tool_project(app, owner, ["calculator"])
    r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    out = await run(app, r.json()["apiKey"], "search for news")
    assert out["status"] == "succeeded"
    assert out["output"] == "I couldn't search the web, sorry."
    [call] = out["tool_calls"]
    assert {k: call[k] for k in ("name", "ok", "error", "urls")} == {
        "name": "web_search",
        "ok": False,
        "error": "There's no tool called web_search.",
        "urls": [],
    }
    # The agent's own token can't call it at the gateway either.
    token = opened(app, (await runtime(app, pid)).agent_token_sealed)
    async with public_client(app) as gw:
        refused = await gw.post("/tools/web_search", json={"query": "news"}, headers=bearer(token))
    assert refused.status_code == 403
    assert refused.json()["error"] == "This agent isn't set up to use web_search."
    await c.aclose()


async def test_a_redeploy_with_other_tools_gets_a_token_with_those_tools(
    app, upstream_mock, fake_target
):
    ScriptUpstream(upstream_mock)
    app.state.tools_http = search_http()
    c, owner = await login(app)
    pid, _ = await tool_project(app, owner, ["calculator"])
    r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running"
    key = r.json()["apiKey"]
    await new_build(app, pid, owner, 2, ["calculator", "web_search"])
    r, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running", shown
    old, new = await tokens(app, owner, "agent")
    assert old.tools == ["calculator"] and old.revoked_at is not None
    assert new.tools == ["calculator", "web_search"] and new.revoked_at is None
    rt = await runtime(app, pid)
    assert opened(app, rt.agent_key_sealed) == key  # the agent's key is kept
    assert rt.agent_token_id == new.id
    assert hash_token(opened(app, rt.agent_token_sealed)) == new.token_hash
    out = await run(app, key, "search for news")
    assert out["tool_calls"][0]["ok"] is True, out
    await c.aclose()


async def test_a_redeploy_with_the_same_tools_keeps_its_token(app, fake_target):
    c, owner = await login(app)
    pid, _ = await tool_project(app, owner, ["calculator"])
    await deploy_now(app, c, pid)
    await new_build(app, pid, owner, 2, ["calculator"])
    _, shown = await deploy_now(app, c, pid)
    assert shown["status"] == "running"
    [token] = await tokens(app, owner, "agent")
    assert token.revoked_at is None and token.tools == ["calculator"]
    assert json.dumps(token.tools) == '["calculator"]'
    await c.aclose()


# --- the real rendered template (review focus 3, end to end) --------------------------------


class ToolUpstream:
    """The agent's model: asks for web_search first, then answers once it has a result."""

    def __init__(self, upstream_mock) -> None:
        self.bodies: list[dict] = []
        upstream_mock.handler = self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        last = body["messages"][-1]["content"]
        answered = isinstance(last, list) and any(b.get("type") == "tool_result" for b in last)
        content = (
            [{"type": "text", "text": "I couldn't search the web, sorry."}]
            if answered
            else [{"type": "tool_use", "id": "toolu_1", "name": "web_search",
                   "input": {"query": "news"}}]
        )  # fmt: skip
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": "end_turn" if answered else "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )


async def test_rendered_calculator_agent_calling_web_search_completes_with_a_tool_error(
    app, upstream_mock, fake_target
):
    prd = PrdView.model_validate({**copy.deepcopy(PRD), "tools": ["calculator"]})
    files = render(prd, {"prompt.md": "You help.\n", "tests/cases.yaml": CASES})
    up = ToolUpstream(upstream_mock)  # the agent runs inside Zerolag, through its gateway
    try:
        c, owner = await login(app)
        data = prd.model_dump(by_alias=True, mode="json")
        async with app.state.sessionmaker() as s:
            p = Project(owner_id=owner, title=data["name"], prompt="A bot", status="ready")
            s.add(p)
            await s.flush()
            s.add(PrdVersion(project_id=p.id, owner_id=owner, version=2, data=data))
            b = Build(project_id=p.id, owner_id=owner, prd_version=2, status="ready")
            s.add(b)
            await s.flush()
            s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in files.items())
            await s.commit()
            pid = p.id
        r, shown = await deploy_now(app, c, pid)
        assert shown["status"] == "running", shown
        assert fake_target.containers == {}
        [token] = await tokens(app, owner, "agent")
        assert token.tools == ["calculator"]
        out = await run(app, r.json()["apiKey"], "search for news")
        assert out["status"] == "succeeded", out
        assert out["output"] == "I couldn't search the web, sorry."
        [call] = out["tool_calls"]
        assert call["name"] == "web_search" and call["ok"] is False
        # The agent offers only its own tools, so it refuses web_search itself before any request;
        # the gateway 403 for a token without the tool is covered in test_tools_gateway.
        assert call["error"] == "There's no tool called web_search."
        # The model was offered only calculator, and got the refusal as a tool_result.
        assert [t["name"] for t in up.bodies[0]["tools"]] == ["calculator"]
        [result] = [b for b in up.bodies[1]["messages"][-1]["content"]
                    if b.get("type") == "tool_result"]  # fmt: skip
        assert "There's no tool called web_search." in json.dumps(result)
        await c.aclose()
    finally:
        await settle_all(app)


def test_agent_call_timeout_covers_a_full_tool_run():
    from zerolag.generate import runner as runner_mod
    from zerolag.runtime.agents import AGENT_TIMEOUT_S

    assert AGENT_TIMEOUT_S == 150 == runner_mod.ATTEMPT_TIMEOUT_S


def test_the_public_proxy_waits_as_long_as_the_agent_and_the_case_runner():
    from zerolag.generate import runner as runner_mod
    from zerolag.runtime import proxy
    from zerolag.runtime.agents import AGENT_TIMEOUT_S

    assert proxy.TIMEOUT_S >= runner_mod.ATTEMPT_TIMEOUT_S == AGENT_TIMEOUT_S
    assert proxy.BODY_TIMEOUT_S == 120  # the inbound body, not the agent's run
