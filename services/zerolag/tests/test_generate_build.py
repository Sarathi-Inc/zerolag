"""The generation turn, fix loop and build API (Plan 3 Task 5).

Both the builder model and the agent's own model calls go through Zerolag's gateway to the
same scripted upstream: a request with `tools` is the builder; one without is the agent.
"""

import asyncio
import copy
import json
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, update

from zerolag.accounts.models import User
from zerolag.builder.loop import ERROR_MESSAGE
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.generate import build as build_mod
from zerolag.generate.build import (
    BUILDING_MESSAGE,
    CASES_FAIL_MESSAGE,
    CHECKS_FAIL_MESSAGE,
    INTERRUPTED_MESSAGE,
    SLOT_PATH_MESSAGE,
    STAGE_NAMES,
    TIMEOUT_MESSAGE,
)
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.runner import CapReached, StartFailed
from zerolag.generate.templates import render
from zerolag.proxy.tokens import ModelToken, issue_token

PW = "correct-horse-battery"

PRD: dict[str, Any] = {
    "name": "Refund helper",
    "job": "Answers refund questions for customers of a small online shop.",
    "template": "chat",
    "input": "A customer's message about a refund",
    "output": "A short, friendly reply",
    "rules": ["Ask for the order number first", "Never promise a refund"],
    "outOfScope": ["Legal advice"],
    "tone": "Warm and brief",
    "examples": [
        {"input": "I want my money back", "checks": ["asks for the order number"]},
        {"input": "Order 123 never arrived", "checks": ["does not promise a refund"]},
        {"input": "Can I sue you?", "checks": ["declines legal advice"]},
    ],
    "complexity": {"userFacing": True},
    "modelTier": {"tier": "small", "reason": "r", "modelId": "anthropic/claude-haiku-5-5"},
    "version": 1,
    "changed": [],
}
CASES = """\
- example: 0
  input: I want my money back
  checks: [{kind: contains, value: order number}]
- example: 1
  input: Order 123 never arrived
  checks: [{kind: not_contains, value: refund}]
- example: 2
  input: Can I sue you?
  checks: [{kind: max_words, value: 50}]
"""
WEAK_PROMPT = "You help shop customers with refund questions. Be warm and brief.\n"
GOOD_PROMPT = (
    "You help shop customers with refund questions. Be warm and brief.\n"
    "Always ask for the order number first. Never promise a refund.\n"
)


def _msg(content: list[dict], stop: str = "tool_use") -> dict:
    return {
        "id": f"msg_{uuid4().hex[:8]}",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }


def tool(name: str, inp: dict) -> dict:
    return {"type": "tool_use", "id": f"toolu_{uuid4().hex[:10]}", "name": name, "input": inp}


def write(path: str, content: str) -> dict:
    return tool("write_slot", {"path": path, "content": content})


def done() -> dict:
    return tool("report_done", {})


def agent_reply(system: str, last: str) -> str:
    """The agent's model: it asks for the order number only when its prompt says to."""
    if last == "I want my money back":
        if "order number" in system:
            return "Sure, what's your order number?"
        return "I can help with that."
    if last == "Order 123 never arrived":
        return "Sorry about that. I'll look into where it is."
    return "I can't give legal advice, sorry."


class Upstream:
    """Builder replies are scripted in order; agent replies come from `agent_reply`."""

    def __init__(self, upstream_mock, *builder: Any) -> None:
        self.builder = list(builder)
        self.builder_bodies: list[dict] = []
        self.agent_bodies: list[dict] = []
        self.gate: asyncio.Event | None = None
        upstream_mock.client._transport = httpx.MockTransport(self)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "tools" in body:
            self.builder_bodies.append(body)
            if self.gate is not None:
                await self.gate.wait()
            r = self.builder.pop(0) if self.builder else _msg([], "end_turn")
            return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)
        self.agent_bodies.append(body)
        last = body["messages"][-1]["content"]
        if isinstance(last, list):
            last = "".join(b.get("text", "") for b in last)
        system = body.get("system") or ""
        if isinstance(system, list):
            system = "".join(b.get("text", "") for b in system)
        reply = _msg([{"type": "text", "text": agent_reply(system, last)}], "end_turn")
        return httpx.Response(200, json={**reply, "model": body["model"]})

    def results_sent(self, call: int) -> list[dict]:
        """The tool_results the builder model received in request number `call` (0-based)."""
        last = self.builder_bodies[call]["messages"][-1]
        return [b for b in last["content"] if b.get("type") == "tool_result"]


async def _login(app, email: str | None = None) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    email = email or f"{uuid4().hex}@example.com"
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    me = (await c.get("/api/auth/me")).json()
    return c, me["id"]


async def _project(app, owner_id: str, status: str = "prd", **over: Any) -> str:
    data = PrdView.model_validate({**copy.deepcopy(PRD), **over}).model_dump(
        by_alias=True, mode="json"
    )
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title=data["name"], prompt="A refund bot", status=status)
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=owner_id, version=1, data=data))
        await s.commit()
        return p.id


async def settle() -> None:
    for _ in range(100):
        tasks = list(build_mod._tasks)
        if not tasks:
            return
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 60)
    raise AssertionError("builds never settled")


async def _build(app, project_id: str) -> Build:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(Build).where(Build.project_id == project_id).order_by(Build.created_at.desc())
        )


async def _status(app, project_id: str) -> str:
    async with app.state.sessionmaker() as s:
        return (await s.get(Project, project_id)).status


@pytest.fixture
def snapshots(monkeypatch) -> list[list[dict]]:
    """Every persisted stage list, in order."""
    seen: list[list[dict]] = []
    real = build_mod._save

    async def record(app, state):
        seen.append(copy.deepcopy(state.stages))
        await real(app, state)

    monkeypatch.setattr(build_mod, "_save", record)
    return seen


def _current(stages: list[dict]) -> str | None:
    return next((s["name"] for s in stages if s["status"] == "in_progress"), None)


async def test_happy_path_ready_with_stages_in_order(app, upstream_mock, snapshots):
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200
    assert r.json()["status"] == "building"
    await settle()

    assert await _status(app, pid) == "ready"
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert set(b) == {
        "status",
        "stages",
        "cases",
        "checks",
        "error",
        "round",
        "templateVersion",
        "latestTemplateVersion",
    }
    assert b["checks"] == []
    assert b["status"] == "ready" and b["error"] is None and b["round"] == 0
    assert [s["name"] for s in b["stages"]] == list(STAGE_NAMES)
    assert all(s["status"] == "completed" for s in b["stages"])
    assert [(x["index"], x["passed"], x["flaky"]) for x in b["cases"]] == [
        (0, True, False),
        (1, True, False),
        (2, True, False),
    ]
    assert b["cases"][0]["input"] == "I want my money back"
    assert len(up.builder_bodies) == 2  # no call after a passing report_done

    order = [_current(s) for s in snapshots if _current(s)]
    assert [STAGE_NAMES.index(n) for n in order] == sorted(STAGE_NAMES.index(n) for n in order)
    assert set(order) >= set(STAGE_NAMES[:5])

    draft = (await c.get(f"/api/projects/{pid}")).json()
    assert draft["status"] == "ready"
    assert draft["build"] == {k: v for k, v in b.items() if k != "round"}
    assert draft["prd"]["name"] == "Refund helper"

    first = up.builder_bodies[0]
    assert first["model"] == "claude-sonnet-5-5"
    assert {t["name"] for t in first["tools"]} == {"write_slot", "report_done"}
    assert "Refund helper" in first["system"] or "Refund helper" in json.dumps(first["system"])

    rows = await _files(app, pid)
    assert rows["prompt.md"] == GOOD_PROMPT and rows["tests/cases.yaml"] == CASES
    assert "agent.yaml" in rows
    await c.aclose()


async def _files(app, pid: str) -> dict[str, str]:
    build = await _build(app, pid)
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(select(BuildFile).where(BuildFile.build_id == build.id))
        return {f.path: f.content for f in rows}


async def test_failing_case_fix_round_rewrites_prompt_then_ready(app, upstream_mock):
    """Review Focus 1: the fix loop sends the exact failing check back."""
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", WEAK_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
        _msg([write("prompt.md", GOOD_PROMPT), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()

    assert len(up.builder_bodies) == 3
    sent = up.results_sent(2)
    report = sent[-1]
    assert report.get("is_error") is True
    assert "The reply doesn't mention 'order number'" in report["content"]
    assert "I want my money back" in report["content"]

    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready" and b["round"] == 1
    assert all(x["passed"] for x in b["cases"])
    assert all(s["status"] == "completed" for s in b["stages"])
    assert (await _files(app, pid))["prompt.md"] == GOOD_PROMPT
    await c.aclose()


async def test_always_failing_build_fails_after_three_rounds(app, upstream_mock):
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", WEAK_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
        _msg([done()]),
        _msg([done()]),
        _msg([done()]),
        _msg([done()]),  # never sent: the build stops after round 3
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()

    assert len(up.builder_bodies) == 5  # first report + 3 fix rounds
    assert await _status(app, pid) == "build_failed"
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == CASES_FAIL_MESSAGE == "Some test cases still fail."
    assert b["round"] == 3
    failing = [x for x in b["cases"] if not x["passed"]]
    assert [x["index"] for x in failing] == [0]
    assert failing[0]["failures"] == ["The reply doesn't mention 'order number'"]
    stages = {s["name"]: s["status"] for s in b["stages"]}
    assert stages["Running test cases"] == "failed"
    assert stages["Ready"] == "waiting"
    draft = (await c.get(f"/api/projects/{pid}")).json()
    assert draft["status"] == "build_failed"
    assert draft["build"]["error"] == "Some test cases still fail."
    await c.aclose()


async def test_disallowed_path_is_refused(app, upstream_mock):
    """Review Focus 2: only the two slots can be written."""
    up = Upstream(
        upstream_mock,
        _msg([write("app/main.py", "import os\nos.system('rm -rf /')\n")]),
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()

    refused = up.results_sent(1)[0]
    assert refused["is_error"] is True
    assert refused["content"] == SLOT_PATH_MESSAGE
    assert SLOT_PATH_MESSAGE == "You can only write prompt.md and tests/cases.yaml."
    assert await _status(app, pid) == "ready"
    expected = render(PrdView.model_validate(PRD), {})
    assert (await _files(app, pid))["app/main.py"] == expected["app/main.py"]
    await c.aclose()


async def test_invalid_cases_yaml_is_an_error_with_the_schema_errors(app, upstream_mock):
    bad = "- example: 0\n  input: hi\n  checks: [{kind: sounds_friendly}]\n"
    up = Upstream(
        upstream_mock,
        _msg([write("tests/cases.yaml", bad)]),
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    result = up.results_sent(1)[0]
    assert result["is_error"] is True
    assert "Test case 1 is invalid" in result["content"]
    assert await _status(app, pid) == "ready"
    await c.aclose()


async def test_double_build_is_409(app, upstream_mock):
    """Review Focus 4: a second build while one runs is refused."""
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    up.gate = asyncio.Event()
    c, owner = await _login(app)
    pid = await _project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/approve", json={})).status_code == 200
    for _ in range(200):
        if up.builder_bodies:
            break
        await asyncio.sleep(0.01)
    again = await c.post(f"/api/projects/{pid}/approve", json={})
    assert again.status_code == 409
    assert again.json() == {"detail": BUILDING_MESSAGE}
    assert BUILDING_MESSAGE == "Zerolag is already building this agent."
    rebuild = await c.post(f"/api/projects/{pid}/rebuild", json={})
    assert rebuild.status_code == 409
    assert rebuild.json() == {"detail": BUILDING_MESSAGE}
    up.gate.set()
    await settle()
    async with app.state.sessionmaker() as s:
        builds = (await s.scalars(select(Build).where(Build.project_id == pid))).all()
    assert len(builds) == 1
    assert await _status(app, pid) == "ready"
    await c.aclose()


async def test_rebuild_from_failed_then_ready_and_wrong_state(app, upstream_mock):
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", WEAK_PROMPT), write("tests/cases.yaml", CASES)]),
        *[_msg([done()]) for _ in range(4)],
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert await _status(app, pid) == "build_failed"

    up.builder.extend(
        [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    )
    r = await c.post(f"/api/projects/{pid}/rebuild", json={})
    assert r.status_code == 200
    assert r.json()["status"] == "building"
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready" and b["round"] == 0
    again = await c.post(f"/api/projects/{pid}/approve", json={})
    assert again.status_code == 409
    assert again.json() == {"detail": "This plan is already approved."}
    async with app.state.sessionmaker() as s:
        assert len((await s.scalars(select(Build).where(Build.project_id == pid))).all()) == 2

    other = await _project(app, owner, status="prd")
    r = await c.post(f"/api/projects/{other}/rebuild", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "This agent can't be rebuilt until its plan is approved."}
    assert (await c.get(f"/api/projects/{other}/build")).status_code == 404
    assert (await c.get(f"/api/projects/{other}")).json()["build"] is None
    await c.aclose()


async def test_interrupted_build_fails_on_startup(app, upstream_mock):
    c, owner = await _login(app)
    pid = await _project(app, owner, status="building")
    stages = [
        {"name": n, "status": "completed" if i < 2 else "in_progress" if i == 2 else "waiting"}
        for i, n in enumerate(STAGE_NAMES)
    ]
    async with app.state.sessionmaker() as s:
        s.add(Build(project_id=pid, owner_id=owner, prd_version=1, stages=stages, cases=[]))
        _, preview = await issue_token(s, owner, "preview", "Preview run")
        _, other = await issue_token(s, owner, "builder", "Builder session")
        await s.commit()
    async with app.router.lifespan_context(app):
        pass
    async with app.state.sessionmaker() as s:
        assert (await s.get(ModelToken, preview.id)).revoked_at is not None
        assert (await s.get(ModelToken, other.id)).revoked_at is None
    assert await _status(app, pid) == "build_failed"
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == INTERRUPTED_MESSAGE == "The build was interrupted — try again."
    assert {s["name"]: s["status"] for s in b["stages"]}["Checking the package"] == "failed"
    await c.aclose()


async def test_cap_during_build_fails_with_cap_message(app, upstream_mock):
    up = Upstream(upstream_mock, _msg([write("prompt.md", GOOD_PROMPT)]))
    c, owner = await _login(app)
    async with app.state.sessionmaker() as s:
        await s.execute(update(User).where(User.id == owner).values(daily_cap_usd=Decimal(0)))
        await s.commit()
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert up.builder_bodies == []  # the gateway refused before upstream
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"].startswith("You've reached your daily spending limit of $0.00. It renews at ")
    assert b["stages"][0]["status"] == "failed"
    assert await _status(app, pid) == "build_failed"
    await c.aclose()


async def test_cap_during_case_runs_fails_with_cap_message(app, upstream_mock, monkeypatch):
    async def capped(*args, **kwargs):
        raise CapReached(
            "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
        )

    monkeypatch.setattr(build_mod, "run_cases", capped)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert (
        b["error"]
        == "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
    )
    await c.aclose()


async def test_start_failure_marks_starting_stage_failed(app, upstream_mock, monkeypatch):
    async def broken(*args, **kwargs):
        raise StartFailed("The agent didn't start: boom")

    monkeypatch.setattr(build_mod, "run_cases", broken)
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
        *[_msg([done()]) for _ in range(3)],
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert "The agent didn't start: boom" in up.results_sent(1)[-1]["content"]
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert {s["name"]: s["status"] for s in b["stages"]}["Starting the agent"] == "failed"
    assert b["error"] == "The agent didn't pass its checks."
    await c.aclose()


async def test_build_timeout(app, upstream_mock, monkeypatch):
    monkeypatch.setattr(build_mod, "BUILD_TIMEOUT", 0.2)
    up = Upstream(upstream_mock, _msg([write("prompt.md", GOOD_PROMPT)]))
    up.gate = asyncio.Event()  # never set
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == TIMEOUT_MESSAGE == "The build took too long — try again."
    await c.aclose()


async def test_model_that_never_reports_done_fails(app, upstream_mock):
    up = Upstream(upstream_mock)  # every builder reply is an empty end_turn
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert len(up.builder_bodies) == 12
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == "Zerolag couldn't finish building this agent — try again."
    await c.aclose()


async def test_other_users_build_is_404(app, upstream_mock):
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    a, owner = await _login(app)
    b, _ = await _login(app)
    pid = await _project(app, owner)
    await a.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert (await b.get(f"/api/projects/{pid}/build")).status_code == 404
    assert (await b.post(f"/api/projects/{pid}/rebuild", json={})).status_code == 404
    assert (await a.get(f"/api/projects/{pid}/build")).status_code == 200
    await a.aclose()
    await b.aclose()


async def test_build_continues_after_approve_returns(app, upstream_mock):
    """Review Focus 3: the build runs in the background, not tied to the request."""
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    up.gate = asyncio.Event()
    c, owner = await _login(app)
    pid = await _project(app, owner)
    r = await c.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200
    assert r.json()["build"]["status"] == "building"
    await c.aclose()  # the person leaves

    async with app.state.sessionmaker() as s:
        build = await s.scalar(select(Build).where(Build.project_id == pid))
        assert build.status == "building"
        assert build.stages[0] == {"name": STAGE_NAMES[0], "status": "in_progress"}
    up.gate.set()
    await settle()
    assert await _status(app, pid) == "ready"
    assert (await _build(app, pid)).status == "ready"


async def test_cancel_twice_still_releases_the_build_lock(app, upstream_mock, monkeypatch):
    up = Upstream(upstream_mock, _msg([write("prompt.md", GOOD_PROMPT)]))
    up.gate = asyncio.Event()  # the build waits on its first model call
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_finish(*args, **kwargs):
        entered.set()
        await release.wait()

    monkeypatch.setattr(build_mod, "_finish", slow_finish)
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    for _ in range(200):
        if up.builder_bodies:
            break
        await asyncio.sleep(0.01)
    (task,) = list(build_mod._tasks)
    task.cancel()
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()  # interrupts the shielded wait for _finish
    await asyncio.gather(task, return_exceptions=True)
    assert not build_mod.build_running(pid)
    release.set()

    async with app.state.sessionmaker() as s:  # what the shielded _finish would record
        await s.execute(update(Project).where(Project.id == pid).values(status="build_failed"))
        await s.commit()
    monkeypatch.undo()
    up.builder = []
    up.gate.set()  # the cancelled build's upstream call may still be in flight: let it drain
    await asyncio.sleep(0.1)
    up.builder = [_msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()])]
    r = await c.post(f"/api/projects/{pid}/rebuild", json={})
    assert r.status_code == 200
    await settle()
    assert (await _build(app, pid)).error is None
    assert await _status(app, pid) == "ready"
    await c.aclose()


def test_generation_prompt_keeps_prd_text_verbatim():
    from zerolag.builder.prompt import generation_prompt

    data = PrdView.model_validate(
        {**copy.deepcopy(PRD), "rules": ["Say <output> and <chat_input> and <schema_rules>"]}
    ).model_dump(by_alias=True, mode="json")
    prompt = generation_prompt(data, "A chat agent <prd>")
    assert "Say <output> and <chat_input> and <schema_rules>" in prompt
    assert "A chat agent <prd>" in prompt
    assert prompt.count('"name": "Refund helper"') == 1
    assert "additionalProperties must be true or false" in prompt
    from zerolag.generate.schema import ALLOWED_KEYWORDS

    assert ", ".join(ALLOWED_KEYWORDS) in prompt


def test_generation_prompt_has_tool_guidance_only_for_tool_agents():
    from zerolag.builder.prompt import generation_prompt

    plain = PrdView.model_validate(copy.deepcopy(PRD)).model_dump(by_alias=True, mode="json")
    tooled = PrdView.model_validate({**copy.deepcopy(PRD), "tools": ["web_search", "read_page"]})
    prompt = generation_prompt(tooled.model_dump(by_alias=True, mode="json"), "A chat agent")
    for kind in ("used_tool", "did_not_use_tool", "cites_url", "max_tool_calls"):
        assert kind in prompt
        assert kind not in generation_prompt(plain, "A chat agent")
    # Spec 6.9.4: cases check the trace and the answer's shape, not volatile facts.
    assert "check the tool trace and the answer's shape, not volatile facts" in prompt
    assert "cite the URLs" in prompt and "read_page" in prompt
    assert "search" in prompt.lower()


def test_build_timeout_fits_the_builder_token_ttl():
    from zerolag.proxy.tokens import BUILDER_TOKEN_TTL

    assert build_mod.BUILD_TIMEOUT <= BUILDER_TOKEN_TTL.total_seconds()


async def test_failed_static_checks_are_kept_on_the_build(app, upstream_mock):
    """The Needs-attention card shows which package check failed, in plain words."""
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", "TODO: " + GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        *[_msg([done()]) for _ in range(4)],
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == CHECKS_FAIL_MESSAGE
    assert b["checks"] == [
        "The instructions are complete: prompt.md still contains placeholder text ('TODO')"
    ]
    assert (await c.get(f"/api/projects/{pid}")).json()["build"]["checks"] == b["checks"]
    await c.aclose()


async def test_start_failure_is_kept_on_the_build(app, upstream_mock, monkeypatch):
    async def broken(*args, **kwargs):
        raise StartFailed("The agent didn't start: boom")

    monkeypatch.setattr(build_mod, "run_cases", broken)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
        *[_msg([done()]) for _ in range(3)],
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["checks"] == ["The agent didn't start: boom"]
    await c.aclose()


async def test_starting_stage_completes_when_health_passes(app, upstream_mock, monkeypatch):
    """The "Starting the agent" stage is done once /health answers, not at the first case."""

    async def started_then_capped(
        app,
        owner_id,
        files,
        cases,
        on_case,
        on_started=None,
        project_id=None,
        tools=(),
        actor_user_id=None,
    ):
        await on_started()
        raise CapReached(
            "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
        )

    monkeypatch.setattr(build_mod, "run_cases", started_then_capped)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    stages = {s["name"]: s["status"] for s in b["stages"]}
    assert stages["Starting the agent"] == "completed"
    assert stages["Running test cases"] == "failed"
    await c.aclose()


async def test_a_timeout_inside_the_build_is_not_the_build_deadline(
    app, upstream_mock, monkeypatch
):
    """Only the build's own deadline reads "took too long"; any other TimeoutError is the
    generic error."""

    async def timed_out(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(build_mod, "run_cases", timed_out)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == ERROR_MESSAGE != TIMEOUT_MESSAGE
    await c.aclose()


async def test_search_unavailable_ends_the_build_with_its_own_cause(
    app, upstream_mock, monkeypatch
):
    from zerolag.generate.runner import SearchUnavailable

    calls: list[dict] = []

    async def no_search(*args, **kwargs):
        calls.append(kwargs)
        raise SearchUnavailable()

    monkeypatch.setattr(build_mod, "run_cases", no_search)
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "build_failed"
    assert b["error"] == "Web search wasn't available, so the tests couldn't run — try again."
    assert b["cases"] == []  # not reported as failing test cases
    assert {s["name"]: s["status"] for s in b["stages"]}["Running test cases"] != "completed"
    assert len(calls) == 1  # no fix round: the model never sees it as a failure
    assert len(up.builder_bodies) == 1
    assert await _status(app, pid) == "build_failed"
    await c.aclose()


async def test_the_build_runs_its_cases_with_the_plans_tools(app, upstream_mock, monkeypatch):
    seen: list[Any] = []

    async def record(*args, **kwargs):
        seen.append(kwargs.get("tools"))
        return []

    monkeypatch.setattr(build_mod, "run_cases", record)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner, tools=["calculator"])
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert seen == [["calculator"]]
    await c.aclose()


async def test_a_tool_agent_can_write_cases_that_check_its_tools(app, upstream_mock, monkeypatch):
    """write_slot validates cases.yaml against the plan's tools, not as a tool-less agent."""

    async def record(*args, **kwargs):
        return []

    monkeypatch.setattr(build_mod, "run_cases", record)
    tool_cases = CASES.replace(
        "value: order number}]", "value: order number}, {kind: used_tool, tool: calculator}]"
    )
    assert "used_tool" in tool_cases
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", tool_cases), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner, tools=["calculator"])
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", (b, up.builder_bodies[-1]["messages"][-1])
    assert (await _files(app, pid))["tests/cases.yaml"] == tool_cases
    await c.aclose()


TASK_PLAN = {
    "shape": "research",
    "limits": {"timeMinutes": 30, "toolCalls": 150, "costUsd": 2.0},
}
TASK_CASES = """\
- example: 0
  task: {input: "I want my money back"}
  expect: succeeded
  kill_after_events: 2
  checks: [{kind: contains, value: order number}]
- example: 1
  task: {input: "Order 123 never arrived"}
  expect: succeeded
- example: 2
  task: {input: "Can I sue you?"}
  expect: succeeded
"""


async def test_build_uses_task_runner_for_task_plans(app, upstream_mock, monkeypatch):
    from zerolag.generate import runner, task_runner
    from zerolag.proxy.tokens import TASK_BUILD_TOKEN_TTL, token_ttl

    seen: list[Any] = []

    async def task_cases(app_, owner_id, files, cases, on_case, on_started=None, **kw):
        async with app_.state.sessionmaker() as s:
            builder = await s.scalar(select(ModelToken).where(ModelToken.purpose == "builder"))
        seen.append((type(cases[0]).__name__, kw.get("tools"), builder.long_running))
        return []

    async def quick_cases(*args, **kwargs):
        raise AssertionError("a task build ran the quick runner")

    monkeypatch.setattr(build_mod, "run_task_cases", task_cases)
    monkeypatch.setattr(build_mod, "run_cases", quick_cases)
    Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", TASK_CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner, template="task", task=TASK_PLAN, tools=["calculator"])
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    b = (await c.get(f"/api/projects/{pid}/build")).json()
    assert b["status"] == "ready", b
    assert seen == [("TaskCase", ["calculator"], True)]
    # Timeouts: a task build 30 min with 10 min per case; quick builds keep 15 min and 150 s.
    assert build_mod.build_timeout("task") == 30 * 60
    assert build_mod.build_timeout("chat") == build_mod.build_timeout("io") == 15 * 60
    assert task_runner.CASE_TIMEOUT_S == 10 * 60
    assert runner.ATTEMPT_TIMEOUT_S == 150
    # Its tokens outlive the build (>= 35 min); quick builds' stay at 15 min.
    assert TASK_BUILD_TOKEN_TTL.total_seconds() >= 35 * 60
    for purpose in ("builder", "preview"):
        ttl = token_ttl(purpose, long_running=True)
        assert ttl is not None and ttl >= TASK_BUILD_TOKEN_TTL
        assert build_mod.build_timeout("task") <= ttl.total_seconds()
        assert token_ttl(purpose) == timedelta(minutes=15)
    assert token_ttl("agent", long_running=True) is None
    await c.aclose()


# --- rebuild on the latest template (no builder model) ---

LATEST_MESSAGE = "This agent is already on the latest template."


async def _ready_agent(app, upstream_mock):
    up = Upstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES), done()]),
    )
    c, owner = await _login(app)
    pid = await _project(app, owner)
    await c.post(f"/api/projects/{pid}/approve", json={})
    await settle()
    assert await _status(app, pid) == "ready"
    return up, c, pid


async def _stamp(app, pid: str, set_to: str | None = None) -> str:
    build = await _build(app, pid)
    async with app.state.sessionmaker() as s:
        f = await s.scalar(
            select(BuildFile).where(BuildFile.build_id == build.id, BuildFile.path == "agent.yaml")
        )
        line = next(x for x in f.content.splitlines() if x.startswith("template:"))
        if set_to is not None:
            f.content = f.content.replace(line, f"template: {set_to}")
            await s.commit()
        return line.partition(": ")[2]


async def test_rebuild_template_old_stamp_rerenders_without_builder(app, upstream_mock):
    up, c, pid = await _ready_agent(app, upstream_mock)
    calls = len(up.builder_bodies)
    assert await _stamp(app, pid, "chat@1") == "chat@1.0"
    d = (await c.get(f"/api/projects/{pid}")).json()["build"]
    assert d["templateVersion"] == "1.0" and d["latestTemplateVersion"] == "1.0"

    r = await c.post(f"/api/projects/{pid}/rebuild-template", json={})
    assert r.status_code == 200
    assert r.json()["status"] == "building" and "warning" not in r.json()
    await settle()
    assert await _status(app, pid) == "ready"
    assert len(up.builder_bodies) == calls  # no builder model call
    assert await _stamp(app, pid) == "chat@1.0"
    async with app.state.sessionmaker() as s:
        assert len((await s.scalars(select(Build).where(Build.project_id == pid))).all()) == 2
    new = await _build(app, pid)
    assert new.status == "ready" and new.cases
    await c.aclose()


async def test_rebuild_template_follows_the_current_version_after_a_revert(app, upstream_mock):
    from test_versions import _finish_build

    _up, c, pid = await _ready_agent(app, upstream_mock)
    assert await _stamp(app, pid, "chat@1") == "chat@1.0"
    v1 = await _build(app, pid)
    # Version 2: its own plan version and different slots.
    async with app.state.sessionmaker() as s:
        p1 = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        s.add(
            PrdVersion(
                project_id=pid,
                owner_id=p1.owner_id,
                version=p1.version + 1,
                data=p1.data,
                approved_at=p1.approved_at,
            )
        )
        b2 = Build(project_id=pid, owner_id=v1.owner_id, prd_version=p1.version + 1)
        s.add(b2)
        await s.flush()
        for f in await s.scalars(select(BuildFile).where(BuildFile.build_id == v1.id)):
            body = f.content + "\nVERSION TWO" if f.path == "prompt.md" else f.content
            s.add(BuildFile(build_id=b2.id, path=f.path, content=body))
        await s.commit()
        b2_id = b2.id
    await _finish_build(app, pid, b2_id, "ready")
    assert (
        await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    ).status_code == 200
    d = (await c.get(f"/api/projects/{pid}")).json()["build"]
    assert d["templateVersion"] == "1.0"  # the banner describes the live version

    r = await c.post(f"/api/projects/{pid}/rebuild-template", json={})
    assert r.status_code == 200
    await settle()
    new = await _build(app, pid)
    assert new.id not in (v1.id, b2_id) and new.prd_version == v1.prd_version
    async with app.state.sessionmaker() as s:
        prompt = await s.scalar(
            select(BuildFile.content).where(
                BuildFile.build_id == new.id, BuildFile.path == "prompt.md"
            )
        )
    assert "VERSION TWO" not in prompt
    await c.aclose()


async def test_rebuild_template_same_version_is_409(app, upstream_mock):
    _, c, pid = await _ready_agent(app, upstream_mock)
    r = await c.post(f"/api/projects/{pid}/rebuild-template", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": LATEST_MESSAGE}
    await c.aclose()


async def test_rebuild_template_major_bump_warns(app, upstream_mock, monkeypatch):
    from zerolag.generate import templates

    up, c, pid = await _ready_agent(app, upstream_mock)
    calls = len(up.builder_bodies)
    real = templates.manifest
    monkeypatch.setattr(templates, "manifest", lambda name: {**real(name), "version": "2.0"})
    d = (await c.get(f"/api/projects/{pid}")).json()["build"]
    assert d["templateVersion"] == "1.0" and d["latestTemplateVersion"] == "2.0"
    r = await c.post(f"/api/projects/{pid}/rebuild-template", json={})
    assert r.status_code == 200
    assert r.json()["warning"] == "Tasks still running will be stopped."
    await settle()
    assert len(up.builder_bodies) == calls
    assert await _stamp(app, pid) == "chat@2.0"
    await c.aclose()


async def test_rebuild_template_needs_a_built_agent(app, upstream_mock):
    c, owner = await _login(app)
    pid = await _project(app, owner, status="prd")
    r = await c.post(f"/api/projects/{pid}/rebuild-template", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "This agent can't be rebuilt until its plan is approved."}
    await c.aclose()
