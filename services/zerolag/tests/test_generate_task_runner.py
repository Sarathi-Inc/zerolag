"""Task builds: the agent runs as a local process (no Docker), reaches Zerolag's gateway
through the relay, and kill cases restart it mid-task.

The agent's model calls go through the relay into this app's gateway and on to the
scripted upstream below: each reply depends on how many tool results the request carries.
"""

import asyncio
import copy
import json
import os
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import httpx2
import pytest
from sqlalchemy import select
from test_generate_runner import PRD, _owner

from zerolag.builder.prd import PrdView
from zerolag.generate import task_runner as tr
from zerolag.generate.cases import parse_cases
from zerolag.generate.gateway_relay import GatewayRelay
from zerolag.generate.runner import CapReached, CaseResult
from zerolag.generate.task_runner import (
    NO_RESTART_MESSAGE,
    REDID_MESSAGE,
    run_task_cases,
)
from zerolag.generate.templates import render
from zerolag.proxy.tokens import ModelToken

TASK = {
    "shape": "research",
    "limits": {"timeMinutes": 30, "toolCalls": 40, "costUsd": 2.0},
    "concurrency": 3,
    "itemConcurrency": 4,
    "summary": False,
}
PROMPT = "You work out sums with the calculator and report the answer.\n"
ANSWER = "The answers are 42 and 2."


def task_package(cases_yaml: str) -> tuple[dict[str, str], list]:
    data = {
        **copy.deepcopy(PRD),
        "template": "task",
        "task": TASK,
        "tools": ["calculator"],
    }
    prd = PrdView.model_validate(data)
    files = render(prd, {"prompt.md": PROMPT, "tests/cases.yaml": cases_yaml}, build_id="b-t7")
    return files, parse_cases(cases_yaml, ["calculator"], template="task", task=prd.task)


def cases(extra: str = "") -> str:
    return (
        "- example: 0\n"
        '  task: {input: "Work out 6*7 and 1+1"}\n'
        "  limits: {time_minutes: 5, tool_calls: 10, cost_usd: 0.5}\n"
        "  expect: succeeded\n"
        "  kill_after_events: 2\n"
        "  checks: [{kind: contains, value: '42'}, {kind: used_tool, tool: calculator}]\n" + extra
    )


def _msg(content: list[dict], stop: str) -> dict:
    return {
        "id": f"msg_{uuid4().hex[:8]}",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


def _calc(expr: str) -> dict:
    return {
        "type": "tool_use",
        "id": f"toolu_{uuid4().hex[:10]}",
        "name": "calculator",
        "input": {"expression": expr},
    }


class Script:
    """The agent's model: no tool result yet → calculate 6*7; one → 1+1 (that reply can be
    held back, so a kill lands while it is in flight); two → the answer."""

    def __init__(self, upstream_mock, delay_second_s: float = 0.0) -> None:
        self.delay_second_s = delay_second_s
        self.calls = 0
        upstream_mock.client._transport = httpx.MockTransport(self)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        text = request.content.decode()
        results = text.count('"tool_result"')
        if results == 0:
            reply = _msg([_calc("6*7")], "tool_use")
        elif results == 1:
            if self.delay_second_s:
                await asyncio.sleep(self.delay_second_s)
            reply = _msg([_calc("1+1")], "tool_use")
        else:
            reply = _msg([{"type": "text", "text": ANSWER}], "end_turn")
        return httpx.Response(200, json=reply)


def _children() -> list[str]:
    out = subprocess.run(
        ["pgrep", "-P", str(os.getpid())], check=False, capture_output=True, text=True
    )
    return [p for p in out.stdout.split() if p]


@pytest.fixture(autouse=True)
def no_leftovers(monkeypatch):
    """Every test leaves no agent process and no temp dir behind."""
    made: list[str] = []
    real = tr.tempfile.mkdtemp

    def spy(*a, **kw):
        d = real(*a, **kw)
        made.append(d)
        return d

    monkeypatch.setattr(tr.tempfile, "mkdtemp", spy)
    before = set(_children())
    yield made
    deadline = time.monotonic() + 5
    while set(_children()) - before and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not set(_children()) - before, "an agent process was left running"
    assert not any(Path(d).exists() for d in made), "a temp dir was left behind"


async def _run(app, owner, files, task_cases, **kw) -> list[CaseResult]:
    return await run_task_cases(app, owner, files, task_cases, lambda r: None, **kw)


async def test_task_case_succeeds(app, upstream_mock, no_leftovers):
    owner = await _owner(app)
    script = Script(upstream_mock)
    files, task_cases = task_package(cases())
    task_cases = [task_cases[0].model_copy(update={"kill_after_events": None})]
    started: list[str] = []
    [result] = await run_task_cases(
        app,
        owner,
        files,
        task_cases,
        lambda r: None,
        on_started=lambda: started.append("up"),
        tools=["calculator"],
    )
    assert result.passed and not result.flaky, result
    assert result.input == "Work out 6*7 and 1+1"
    assert started == ["up"]
    assert script.calls == 3
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.purpose == "preview"
    assert token.long_running is True
    assert token.max_tool_calls == 40  # the plan's limit
    assert token.tools == ["calculator"]
    assert token.revoked_at is not None
    assert no_leftovers  # it used a temp dir (removed: the fixture checks)


async def test_kill_case_resumes_and_passes(app, upstream_mock):
    owner = await _owner(app)
    # Events: 1 running, 2 the first tool call. The kill lands while the second model
    # call is held back; the restarted agent resumes from its checkpoints.
    script = Script(upstream_mock, delay_second_s=3.0)
    files, task_cases = task_package(cases())
    relays: list[GatewayRelay] = []
    real = tr.GatewayRelay

    def spy(app_):
        relays.append(real(app_))
        return relays[-1]

    pids: list[int] = []
    real_start = tr.AgentProcess.start

    async def start(self, wait_s, *, restart=False):
        ok = await real_start(self, wait_s, restart=restart)
        if self.proc is not None:
            pids.append(self.proc.pid)
        return ok

    tr_mp = pytest.MonkeyPatch()
    tr_mp.setattr(tr, "GatewayRelay", spy)
    tr_mp.setattr(tr.AgentProcess, "start", start)
    try:
        [result] = await _run(app, owner, files, task_cases, tools=["calculator"])
    finally:
        tr_mp.undo()
    assert result.passed and not result.flaky, result
    assert len(set(pids)) == 2  # started, then restarted after the kill
    exprs = [json.loads(c.body)["expression"] for c in relays[0].tool_calls]
    assert sorted(exprs) == ["1+1", "6*7"]  # the finished tool call never ran again
    assert script.calls >= 3


async def test_kill_case_without_restart_fails_plainly(app, upstream_mock, monkeypatch):
    owner = await _owner(app)
    Script(upstream_mock, delay_second_s=3.0)
    files, task_cases = task_package(cases())
    monkeypatch.setattr(tr, "RESTART_WAIT_S", 2.0)
    # the restart starts a process that never answers /health
    monkeypatch.setattr(
        tr, "_restart_argv", lambda port: [sys.executable, "-c", "import time; time.sleep(600)"]
    )
    starts: list[bool] = []
    real_start = tr.AgentProcess.start

    async def start(self, wait_s, *, restart=False):
        starts.append(restart)
        began = time.monotonic()
        ok = await real_start(self, wait_s, restart=restart)
        if restart:
            waits.append(time.monotonic() - began)
        return ok

    waits: list[float] = []
    monkeypatch.setattr(tr.AgentProcess, "start", start)
    began = time.monotonic()
    [result] = await _run(app, owner, files, task_cases, tools=["calculator"])
    assert time.monotonic() - began < 90
    assert not result.passed and not result.flaky
    assert result.failures == [NO_RESTART_MESSAGE]
    # not rerun like flakiness: one start, one restart, one wait for it
    assert starts == [False, True]
    assert len(waits) == 1 and 2.0 <= waits[0] < 2.0 + 3
    assert NO_RESTART_MESSAGE == "The agent didn't come back after a restart."


async def test_cancel_case(app, upstream_mock):
    owner = await _owner(app)
    Script(upstream_mock, delay_second_s=3.0)
    cancel = (
        "- example: 1\n"
        '  task: {input: "Work out 6*7 and 1+1, slowly"}\n'
        "  expect: cancelled\n"
        "  cancel_after_events: 2\n"
    )
    files, task_cases = task_package(cases(cancel))
    [result] = await _run(app, owner, files, task_cases[1:], tools=["calculator"])
    assert result.passed and not result.flaky, result


async def test_cap_reached_mid_case(app, upstream_mock):
    owner = await _owner(app, cap=Decimal(0))
    script = Script(upstream_mock)
    files, task_cases = task_package(cases())
    with pytest.raises(CapReached) as exc:
        await _run(app, owner, files, task_cases, tools=["calculator"])
    assert str(exc.value).startswith(
        "You've reached your daily spending limit of $0.00. It renews at 00:00 UTC on "
    )
    assert script.calls == 0  # the gateway refused before upstream


def test_redid_counts_finished_calls_run_again_after_the_kill():
    from zerolag.generate.gateway_relay import ToolCall

    def call(expr: str, status: int | None = 200, run: str = "t1") -> ToolCall:
        return ToolCall(run, "web_search", json.dumps({"query": expr}).encode(), status)

    # the same search three times is the agent's own business (no kill, or all before it)
    assert not tr.redid([], [call("q")] * 3, "t1")
    assert not tr.redid([call("q")] * 3, [], "t1")
    # one rerun of a finished call is allowed (it may have been in flight at the kill)
    assert not tr.redid([call("q")], [call("q")], "t1")
    # a call finished before the kill, run twice after it: finished work redone
    assert tr.redid([call("q")], [call("q"), call("q")], "t1")
    # refused or unanswered before the kill: retrying it is not redoing work
    assert not tr.redid([call("q", 429)], [call("q"), call("q")], "t1")
    assert not tr.redid([call("q", None)], [call("q"), call("q")], "t1")
    # other tasks and other inputs don't count
    assert not tr.redid([call("q")], [call("q", run="t2")] * 2, "t1")
    assert not tr.redid([call("q")], [call("r"), call("r")], "t1")
    assert REDID_MESSAGE == "The agent redid finished work after a restart."


async def _raw_get(url: str, path: str) -> int:
    """A request sent byte for byte (an HTTP client would resolve dot segments itself)."""
    host, port = url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
    await writer.drain()
    status = int((await reader.readline()).split()[1])
    writer.close()
    await writer.wait_closed()
    return status


async def test_relay_refuses_paths_that_leave_the_gateways(app):
    hits: list[str] = []

    async def secret() -> dict[str, str]:
        hits.append("secret")
        return {"secret": "yes"}

    app.add_api_route("/api/secret", secret)
    relay = GatewayRelay(app)
    url = await relay.start()
    try:
        for probe in (
            "/gateway/../api/secret",
            "/gateway/%2e%2e/api/secret",
            "/tools/..%2Fapi/secret",
            "/tools/%2E%2E%2Fapi%2Fsecret",
            "/gateway/./../api/secret",
            "/tools/..%5Capi/secret",
            "/gateway/x%3F/api/secret",
            "/gateway/x%23/../api",
            "/gateway/%252e%252e/api/secret",
            "/gateway/..%09/api/secret",
        ):
            assert await _raw_get(url, probe) == 404, probe
        assert hits == []
        assert relay.tool_calls == []
    finally:
        await relay.stop()


async def test_relay_streams_and_stops(app, upstream_mock):
    owner = await _owner(app)
    chunks = [f"data: {i}\n\n".encode() for i in range(5)]

    async def stream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_aiter(chunks),
            headers={"content-type": "text/event-stream"},
        )

    upstream_mock.client._transport = httpx.MockTransport(stream)
    from zerolag.generate.runner import issue_preview_token

    token, _ = await issue_preview_token(app, owner, None, [])
    relay = GatewayRelay(app)
    url = await relay.start()
    assert url.startswith("http://127.0.0.1:")
    try:
        async with httpx2.AsyncClient(base_url=url) as c:
            async with c.stream(
                "POST",
                "/gateway/v1/messages",
                headers={"x-api-key": token, "anthropic-version": "2023-06-01"},
                json={
                    "model": "claude-haiku-5-5",
                    "max_tokens": 10,
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            ) as r:
                assert r.status_code == 200
                body = b"".join([c async for c in r.aiter_bytes()])
            assert body == b"".join(chunks)
            r = await c.post("/tools/calculator", json={"expression": "2+2"})
            assert r.status_code in (401, 403)  # reached the tool gateway (no token)
            assert (await c.get("/admin")).status_code == 404  # only the two gateways
        assert [c.name for c in relay.tool_calls] == ["calculator"]
    finally:
        await relay.stop()
    with pytest.raises(httpx2.HTTPError):
        async with httpx2.AsyncClient(base_url=url, timeout=2) as c:
            await c.get("/gateway/v1/models")
    await relay.stop()  # twice is fine


async def _aiter(chunks: list[bytes]) -> Any:
    for c in chunks:
        await asyncio.sleep(0)
        yield c
