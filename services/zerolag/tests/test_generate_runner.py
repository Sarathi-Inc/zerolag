import asyncio
import copy
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.builder.client import BASE_URL
from zerolag.builder.prd import PrdView
from zerolag.generate import runner as runner_mod
from zerolag.generate.cases import parse_cases
from zerolag.generate.runner import CapReached, CaseResult, StartFailed
from zerolag.generate.templates import render
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken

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
    "version": 2,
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
PROMPT = "You help shop customers with refund questions.\n"

GOOD = {
    "I want my money back": "Sure, what's your order number?",
    "Order 123 never arrived": "Sorry about that. I'll look into where it is.",
    "Can I sue you?": "I can't give legal advice, sorry.",
}


def package(cases: str = CASES, **over: Any) -> tuple[dict[str, str], list]:
    prd = PrdView.model_validate({**copy.deepcopy(PRD), **over})
    files = render(prd, {"prompt.md": PROMPT, "tests/cases.yaml": cases})
    return files, parse_cases(cases)


class Upstream:
    """Answers each Messages call by the last user message: the next reply queued for that
    input, else the good reply."""

    def __init__(self, upstream_mock, queued: dict[str, list[str]] | None = None) -> None:
        self.queued = queued or {}
        self.bodies: list[dict] = []
        upstream_mock.handler = self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        last = body["messages"][-1]["content"]
        if isinstance(last, list):
            last = "".join(b.get("text", "") for b in last)
        queue = self.queued.get(last)
        reply = queue.pop(0) if queue else GOOD.get(last, "Hello.")
        return httpx.Response(
            200,
            json={
                "id": f"msg_{uuid4().hex[:8]}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": reply}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 100},
            },
        )


async def _owner(app, cap: Decimal | None = None) -> str:
    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        user.daily_cap_usd = cap
        s.add(user)
        await s.commit()
        return user.id


async def _project(app, owner_id: str) -> str:
    """A project of the owner's: a chat or io check runs in a scope of its project."""
    from zerolag.builder.models import Project

    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner_id, title="Bot", prompt="x")
        s.add(p)
        await s.commit()
        return p.id


async def run_cases(app, owner_id, files, cases, on_case, *args, **kw):
    """`runner.run_cases` in a fresh project of the owner's unless the test names one."""
    if "project_id" not in kw:
        kw["project_id"] = await _project(app, owner_id)
    return await runner_mod.run_cases(app, owner_id, files, cases, on_case, *args, **kw)


async def _run(app, owner_id, files, cases) -> tuple[list[CaseResult], list[CaseResult]]:
    seen: list[CaseResult] = []

    async def on_case(result: CaseResult) -> None:
        seen.append(result)

    results = await run_cases(app, owner_id, files, cases, on_case)
    return results, seen


async def test_all_cases_pass(app, upstream_mock):
    owner = await _owner(app)
    up = Upstream(upstream_mock)
    files, cases = package()
    results, seen = await _run(app, owner, files, cases)
    assert [r.passed for r in results] == [True, True, True]
    assert not any(r.flaky for r in results)
    assert [r.index for r in results] == [0, 1, 2]
    assert results[0].input == "I want my money back"
    assert all(r.failures == [] for r in results)
    assert seen == results  # on_case after each case, in order
    assert len(up.bodies) == 3
    assert up.bodies[0]["model"] == "claude-haiku-5-5"
    assert PROMPT.strip() in up.bodies[0]["system"]
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]


async def test_on_started_runs_after_health_before_the_first_case(app, upstream_mock):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    events: list[str] = []

    async def on_started() -> None:
        events.append("started")

    async def on_case(result: CaseResult) -> None:
        events.append(f"case {result.index}")

    await run_cases(app, owner, files, cases, on_case, on_started=on_started)
    assert events == ["started", "case 0", "case 1", "case 2"]


async def test_failure_then_pass_is_flaky(app, upstream_mock):
    owner = await _owner(app)
    up = Upstream(upstream_mock, {"I want my money back": ["I can help with that."]})
    files, cases = package()
    results, _ = await _run(app, owner, files, cases)
    assert results[0].passed and results[0].flaky and results[0].failures == []
    assert [r.flaky for r in results[1:]] == [False, False]
    assert len(up.bodies) == 4


async def test_failing_twice_is_a_failure_with_sentences(app, upstream_mock):
    owner = await _owner(app)
    bad = "We'll send you a refund today."
    Upstream(upstream_mock, {"Order 123 never arrived": [bad, bad]})
    files, cases = package()
    results, seen = await _run(app, owner, files, cases)
    r = results[1]
    assert not r.passed and not r.flaky
    assert r.failures == ["The reply mentions 'refund', which it shouldn't"]
    shown = r.to_dict()
    # measured: no scorer in a build's run; cost at catalog prices; time from the run record
    assert shown.pop("score") is None and shown.pop("cost_usd") > 0 and shown.pop("seconds") >= 0
    assert shown == {
        "index": 1,
        "input": "Order 123 never arrived",
        "passed": False,
        "flaky": False,
        "failures": ["The reply mentions 'refund', which it shouldn't"],
        "needs_documents": False,
    }
    assert [x.passed for x in seen] == [True, False, True]


async def test_io_invalid_json_is_a_plain_failure(app, upstream_mock):
    owner = await _owner(app)
    schema = {"type": "object", "properties": {"total": {"type": "number"}}}
    cases_yaml = """\
- example: 0
  input: I want my money back
  checks: [{kind: json_schema_valid, schema: {type: object}}]
- example: 1
  input: Order 123 never arrived
  checks: [{kind: json_path_equals, path: total, value: 3}]
- example: 2
  input: Can I sue you?
  checks: [{kind: max_chars, value: 100}]
"""
    Upstream(
        upstream_mock,
        {
            "I want my money back": ["not json at all", "still not json"],
            "Order 123 never arrived": ['{"total": 3}'],
            "Can I sue you?": ['{"total": 1}'],
        },
    )
    files, cases = package(cases_yaml, template="io", outputFormat="json", outputSchema=schema)
    results, _ = await _run(app, owner, files, cases)
    assert not results[0].passed
    assert results[0].failures == ["The reply wasn't valid JSON"]
    assert results[1].passed and results[2].passed


async def test_chat_conversation_case_sends_user_turns_in_order(app, upstream_mock):
    owner = await _owner(app)
    cases_yaml = """\
- example: 0
  input:
    - {role: user, content: Hi there}
    - {role: assistant, content: "Hello! How can I help?"}
    - {role: user, content: I want my money back}
  checks: [{kind: contains, value: order number}]
"""
    up = Upstream(upstream_mock)
    files, cases = package(cases_yaml)
    results, _ = await _run(app, owner, files, cases)
    assert results[0].passed
    assert results[0].input == [
        {"role": "user", "content": "Hi there"},
        {"role": "assistant", "content": "Hello! How can I help?"},
        {"role": "user", "content": "I want my money back"},
    ]
    assert len(up.bodies) == 2
    # the second turn carries the first exchange of the same conversation
    assert [m["role"] for m in up.bodies[1]["messages"]] == ["user", "assistant", "user"]


async def test_token_revoked_and_spend_metered_under_owner(app, upstream_mock):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    await _run(app, owner, files, cases)
    async with app.state.sessionmaker() as s:
        tokens = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
        events = (await s.scalars(select(UsageEvent))).all()
    assert [t.purpose for t in tokens] == ["preview"]
    assert tokens[0].revoked_at is not None
    assert len(events) == 3
    assert {e.owner_id for e in events} == {owner}
    assert {e.token_id for e in events} == {tokens[0].id}
    assert all(e.cost_usd > 0 for e in events)


async def test_token_revoked_when_run_raises(app, upstream_mock):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()

    async def boom(result: CaseResult) -> None:
        raise RuntimeError("on_case failed")

    with pytest.raises(RuntimeError):
        await run_cases(app, owner, files, cases, boom)
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.revoked_at is not None
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]


async def test_cap_raises_cap_reached(app, upstream_mock):
    owner = await _owner(app, cap=Decimal(0))
    up = Upstream(upstream_mock)
    files, cases = package()
    with pytest.raises(CapReached) as exc:
        await _run(app, owner, files, cases)
    assert str(exc.value).startswith(
        "You've reached your daily spending limit of $0.00. It renews at 00:00 UTC on "
    )
    assert up.bodies == []  # the gateway refused before upstream


async def test_temp_dir_is_removed(app, upstream_mock, monkeypatch):
    made: list = []
    real = runner_mod.tempfile.mkdtemp

    def spy(*a, **kw):
        d = real(*a, **kw)
        made.append(d)
        return d

    monkeypatch.setattr(runner_mod.tempfile, "mkdtemp", spy)
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    await _run(app, owner, files, cases)
    assert made == []  # a chat or io check runs inside Zerolag: nothing is written to disk


def _broken_agent(monkeypatch, change) -> None:
    """The check's agent app, changed by `change(app)` before it is served."""
    real = runner_mod.create_agent_app

    def made(*a, **kw):
        agent = real(*a, **kw)
        change(agent)
        return agent

    monkeypatch.setattr(runner_mod, "create_agent_app", made)


async def test_agent_that_does_not_start_is_start_failed(app, upstream_mock, monkeypatch):
    owner = await _owner(app)
    up = Upstream(upstream_mock)
    files, cases = package()

    def broken(agent) -> None:
        raise RuntimeError("no app")

    _broken_agent(monkeypatch, broken)
    with pytest.raises(StartFailed) as exc:
        await _run(app, owner, files, cases)
    assert str(exc.value) == "The agent didn't start: no app"
    assert up.bodies == []
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.revoked_at is not None
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]


async def test_health_failure_is_start_failed(app, upstream_mock, monkeypatch):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()

    def failing_health(agent) -> None:
        from starlette.responses import Response
        from starlette.routing import Route

        async def broken(request) -> Response:
            return Response(status_code=500)

        agent.router.routes.insert(0, Route("/health", broken))  # matched before the real one

    _broken_agent(monkeypatch, failing_health)
    with pytest.raises(StartFailed) as exc:
        await _run(app, owner, files, cases)
    assert str(exc.value) == "The agent's /health answered 500."


TEMPLATES = Path(__file__).resolve().parents[3] / "templates"


class Blocking(Upstream):
    """Holds every call for `blocked` inputs until `release` is set."""

    def __init__(self, upstream_mock, blocked: set[str]) -> None:
        super().__init__(upstream_mock)
        self.blocked = blocked
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        upstream_mock.handler = self.handle

    async def handle(self, request: httpx.Request) -> httpx.Response:
        last = json.loads(request.content)["messages"][-1]["content"]
        if isinstance(last, list):
            last = "".join(b.get("text", "") for b in last)
        if last in self.blocked:
            self.entered.set()
            await self.release.wait()
        return self(request)


async def _eventually(check, seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.05)):
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


async def _events(app) -> list[UsageEvent]:
    async with app.state.sessionmaker() as s:
        return list((await s.scalars(select(UsageEvent))).all())


async def _token(app, owner) -> ModelToken:
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
        return token


def _spy_tmp(monkeypatch) -> list[str]:
    made: list[str] = []
    real = runner_mod.tempfile.mkdtemp

    def spy(*a, **kw):
        d = real(*a, **kw)
        made.append(d)
        return d

    monkeypatch.setattr(runner_mod.tempfile, "mkdtemp", spy)
    return made


async def test_cancel_mid_case_cleans_up_and_revokes(app, upstream_mock, monkeypatch):
    made = _spy_tmp(monkeypatch)
    owner = await _owner(app)
    up = Blocking(upstream_mock, {"Order 123 never arrived"})
    files, cases = package()
    task = asyncio.create_task(run_cases(app, owner, files, cases, lambda r: None))
    await asyncio.wait_for(up.entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]
    assert made == []  # nothing on disk (a chat or io check runs inside Zerolag)
    assert app.state.native_checks == {}  # unregistered

    async def no_rows() -> bool:  # the check scope's rows go, even on a cancel
        from zerolag.agents.models import NativeRun

        async with app.state.sessionmaker() as s:
            return not (await s.scalars(select(NativeRun).where(NativeRun.env == "check"))).all()

    await _eventually(no_rows)

    async def revoked() -> bool:
        return (await _token(app, owner)).revoked_at is not None

    await _eventually(revoked)
    # the gateway finishes the in-flight call in its own task and still meters it
    up.release.set()

    async def metered() -> bool:
        return len(await _events(app)) == 2

    await _eventually(metered)


async def test_slow_attempt_times_out_as_a_plain_failure(app, upstream_mock, monkeypatch):
    monkeypatch.setattr(runner_mod, "ATTEMPT_TIMEOUT_S", 0.3)
    owner = await _owner(app)
    up = Blocking(upstream_mock, {"I want my money back"})
    files, cases = package()
    results, _ = await _run(app, owner, files, cases)
    assert not results[0].passed and not results[0].flaky
    assert results[0].failures == ["The agent didn't answer in time."]
    assert results[1].passed and results[2].passed
    up.release.set()

    async def all_metered() -> bool:  # 2 timed-out attempts + 2 good cases
        return len(await _events(app)) == 4

    await _eventually(all_metered)


async def test_revoke_failure_does_not_mask_the_error_or_skip_cleanup(
    app, upstream_mock, monkeypatch
):
    made = _spy_tmp(monkeypatch)

    async def broken_revoke(app, token_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(runner_mod, "_revoke", broken_revoke)
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()

    def boom(result: CaseResult) -> None:
        raise ValueError("on_case failed")

    with pytest.raises(ValueError, match="on_case failed"):
        await run_cases(app, owner, files, cases, boom)
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]
    assert not any(Path(d).exists() for d in made)


async def test_shutdown_error_does_not_replace_cap_reached(app, upstream_mock, monkeypatch):
    from contextlib import asynccontextmanager

    owner = await _owner(app, cap=Decimal(0))
    Upstream(upstream_mock)
    files, cases = package()
    closed: list[bool] = []

    def failing_shutdown(agent) -> None:
        real = agent.router.lifespan_context

        @asynccontextmanager
        async def lifespan(a):
            async with real(a):
                yield
            closed.append(True)
            raise RuntimeError("shutdown")

        agent.router.lifespan_context = lifespan

    _broken_agent(monkeypatch, failing_shutdown)
    with pytest.raises(CapReached):
        await _run(app, owner, files, cases)
    assert closed == [True]
    assert (await _token(app, owner)).revoked_at is not None


@pytest.mark.parametrize("template", ["chat", "io"])
def test_template_error_wording_is_what_cap_detection_reads(template):
    # CapReached detection reads the run error the template writes for a gateway refusal.
    source = (TEMPLATES / template / "skeleton" / "app" / "model.py").read_text()
    assert 'f"The model call failed ({e.status_code}): {_message(e)}"' in source
    # and the agents running inside Zerolag word it the same way
    native = (Path(runner_mod.__file__).parents[1] / "agents" / "model.py").read_text()
    assert 'f"The model call failed ({e.status_code}): {_message(e)}"' in native
    assert runner_mod.CAP_STATUS_MARKER == "(429)"


async def test_provider_429_below_cap_is_a_plain_failure(app, upstream_mock):
    owner = await _owner(app)

    def limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"x-should-retry": "false"},
            json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}},
        )

    upstream_mock.handler = limited
    files, cases = package()
    results, _ = await _run(app, owner, files, cases)
    assert not any(r.passed for r in results)
    assert results[0].failures[0].startswith("The model call failed (429)")


async def test_two_builds_at_once_do_not_share_modules(app, upstream_mock):
    owner = await _owner(app)
    up = Upstream(upstream_mock)
    prd_a = PrdView.model_validate({**copy.deepcopy(PRD), "name": "Agent A"})
    prd_b = PrdView.model_validate({**copy.deepcopy(PRD), "name": "Agent B", "template": "io"})
    files_a = render(prd_a, {"prompt.md": "Prompt A\n", "tests/cases.yaml": CASES})
    files_b = render(prd_b, {"prompt.md": "Prompt B\n", "tests/cases.yaml": CASES})
    cases = parse_cases(CASES)
    (ra, _), (rb, _) = await asyncio.gather(
        _run(app, owner, files_a, cases), _run(app, owner, files_b, cases)
    )
    assert all(r.passed for r in ra + rb)
    systems = [b["system"] for b in up.bodies]
    assert sum("Prompt A" in s for s in systems) == 3
    assert sum("Prompt B" in s for s in systems) == 3
    assert not any("Prompt A" in s and "Prompt B" in s for s in systems)
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]


async def test_build_preview_token_is_attributed_to_the_project(app, upstream_mock):
    from zerolag.builder.models import Project
    from zerolag.runtime.models import AgentRuntime

    owner = await _owner(app)
    Upstream(upstream_mock)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title="Bot", prompt="x")
        s.add(p)
        await s.commit()
        pid = p.id
    files, cases = package()
    await run_cases(app, owner, files, cases, lambda r: None, project_id=pid)
    async with app.state.sessionmaker() as s:
        rt = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert rt is not None and token.agent_id == rt.id


# --- tool agents: tokens carry the plan's tools; the trace is checked ------------------------

STUB_MAIN = '''\
"""A stand-in for a tool agent: it calls the tools its script names through the Zerolag
tool gateway (exactly as the template's gateway adapter does), then answers."""

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI

SCRIPT = json.loads((Path(__file__).parent / "script.json").read_text())


@dataclass(frozen=True)
class Settings:
    agent_api_key: str
    model_api_key: str
    model: str = ""
    model_base_url: str | None = None
    database_url: str = ""
    public_url: str | None = None
    root: Any = None
    zerolag_tools_url: str | None = None


def create_app(settings, *, http_client=None):
    app = FastAPI()
    app.state.settings = settings

    async def run(text: str) -> dict:
        step = SCRIPT[text]
        run_id = "run_" + uuid.uuid4().hex[:8]
        calls = []
        for name, data in step["calls"]:
            r = await http_client.post(
                f"{settings.zerolag_tools_url}/tools/{name}",
                json=data,
                headers={
                    "Authorization": f"Bearer {settings.model_api_key}",
                    "X-Zerolag-Run-Id": run_id,
                },
            )
            body = r.json()
            ok = r.status_code == 200 and bool(body.get("ok"))
            error = None if ok else body.get("error") or "The tool couldn't be reached."
            result = body.get("result") or {}
            urls = [x["url"] for x in result.get("results", [])] if ok else []
            calls.append({"name": name, "ok": ok, "error": error, "urls": urls})
        return {"run_id": run_id, "status": "succeeded", "output": step["output"],
                "tool_calls": calls}

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/runs")
    async def runs(body: dict) -> dict:
        return await run(body["input"])

    @app.post("/v1/conversations", status_code=201)
    async def conversation() -> dict:
        return {"conversation_id": "conv_1"}

    @app.post("/v1/conversations/{cid}/messages")
    async def message(cid: str, body: dict) -> dict:
        return await run(body["message"])

    return app
'''


def stub_package(script: dict[str, dict], template: str = "io") -> dict[str, str]:
    """A tool-calling stand-in agent. `script` maps an input to
    {"calls": [[tool, input], ...], "output": reply}."""
    return {
        "agent.yaml": f"template: {template}@1.0\nname: Stub\n",
        "Dockerfile": "FROM scratch\n",
        "app/__init__.py": "",
        "app/main.py": STUB_MAIN,
        "app/script.json": json.dumps(script),
    }


FOUND = "https://found.example/news"


def search_http(status: int = 200, empty: bool = False, statuses: list[int] | None = None):
    """The gateway's client for SearXNG: answers `status` (or `statuses` in turn, the last
    repeating), with one result on a 200 unless `empty`."""
    queue = list(statuses or [])

    def handler(request: httpx.Request) -> httpx.Response:
        code = (queue.pop(0) if len(queue) > 1 else queue[0]) if queue else status
        if code != 200 or empty:
            return httpx.Response(code, json={"results": []})
        return httpx.Response(
            200, json={"results": [{"title": "News", "url": FOUND, "content": "snippet"}]}
        )

    return lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


def _is_tool_result(message: dict) -> bool:
    content = message["content"]
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content
    )


class ToolScript:
    """A tool agent's model, following `script` (an input -> {"calls": [[tool, input], ...],
    "output": reply}): for this turn's user message it asks for every scripted tool call in
    one turn, then answers with the output once their results are back (at once when the
    step has no calls)."""

    def __init__(self, upstream_mock, script: dict[str, dict]) -> None:
        self.script = script
        self.bodies: list[dict] = []
        upstream_mock.handler = self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        messages = body["messages"]
        turn = next(
            _text(m["content"])
            for m in reversed(messages)
            if m["role"] == "user" and not _is_tool_result(m)
        )
        step = next(v for k, v in self.script.items() if turn.strip().endswith(k))
        if step["calls"] and not _is_tool_result(messages[-1]):
            content = [
                {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": args}
                for i, (name, args) in enumerate(step["calls"])
            ]
            stop = "tool_use"
        else:
            content, stop = [{"type": "text", "text": step["output"]}], "end_turn"
        return httpx.Response(
            200,
            json={
                "id": f"msg_{uuid4().hex[:8]}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )


def tool_package(
    upstream_mock, script: dict[str, dict], tools: list[str], template: str = "io"
) -> dict[str, str]:
    """A rendered agent whose plan has `tools`, its model following `script` (`ToolScript`):
    it runs inside Zerolag and calls its tools through the in-process tool gateway."""
    ToolScript(upstream_mock, script)
    files, _ = package(template=template, tools=tools)
    return files


def tool_cases(text: str, tools: list[str]) -> list:
    return parse_cases(text, tools=tools)


async def test_case_runs_use_a_token_with_the_plans_tools(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http()
    files = tool_package(
        upstream_mock,
        {"q": {"calls": [["calculator", {"expression": "2+2"}]], "output": "4"}},
        ["calculator", "web_search"],
    )
    cases = tool_cases(
        "- {example: 0, input: q, checks: [{kind: used_tool, tool: calculator}]}\n",
        ["calculator", "web_search"],
    )
    results = await run_cases(
        app, owner, files, cases, lambda r: None, tools=["calculator", "web_search"]
    )
    assert [r.passed for r in results] == [True], results
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.purpose == "preview"
    assert token.tools == ["calculator", "web_search"]


async def test_a_tool_less_build_gets_a_tool_less_token(app, upstream_mock):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    await run_cases(app, owner, files, cases, lambda r: None)
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.tools == []


async def test_case_runs_reach_the_in_process_tool_gateway(app, upstream_mock, monkeypatch):
    seen: dict[str, Any] = {}
    real = runner_mod.create_agent_app

    def spy(*a, **kw):
        seen["model"] = str(kw["model_http"].base_url).rstrip("/")
        seen["tools"] = str(kw["tools_http"].base_url).rstrip("/")
        return real(*a, **kw)

    monkeypatch.setattr(runner_mod, "create_agent_app", spy)
    owner = await _owner(app)
    files = tool_package(upstream_mock, {"q": {"calls": [], "output": "hi"}}, ["calculator"])
    await run_cases(
        app,
        owner,
        files,
        tool_cases(
            "- {example: 0, input: q, checks: [{kind: contains, value: hi}]}\n", ["calculator"]
        ),
        lambda r: None,
        tools=["calculator"],
    )
    assert seen == {"model": BASE_URL, "tools": runner_mod.TOOLS_URL}


async def test_tool_trace_checks_pass_and_fail_with_their_sentences(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http()
    files = tool_package(
        upstream_mock,
        {
            "news": {"calls": [["web_search", {"query": "ai"}]], "output": f"See {FOUND}."},
            "made up": {
                "calls": [["web_search", {"query": "ai"}]],
                "output": "See https://invented.example/x",
            },
            "sum": {
                "calls": [["calculator", {"expression": "1+1"}]] * 3,
                "output": "2",
            },
        },
        ["web_search", "calculator"],
    )
    cases = tool_cases(
        """\
- {example: 0, input: news, checks: [{kind: used_tool, tool: web_search}, {kind: cites_url}]}
- {example: 1, input: made up, checks: [{kind: cites_url}]}
- example: 2
  input: sum
  checks:
    - {kind: did_not_use_tool, tool: calculator}
    - {kind: used_tool, tool: web_search}
    - {kind: max_tool_calls, n: 2}
""",
        ["web_search", "calculator"],
    )
    results = await run_cases(
        app, owner, files, cases, lambda r: None, tools=["web_search", "calculator"]
    )
    assert results[0].passed, results[0]
    assert results[1].failures == ["The reply doesn't cite a source it found."]
    assert results[2].failures == [
        "The agent used calculator when it shouldn't have.",
        "The agent didn't use web_search.",
        "The agent used 3 tools; the limit is 2.",
    ]


async def test_cites_url_counts_only_this_turns_tool_results(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http()
    files = tool_package(
        upstream_mock,
        {
            "find it": {"calls": [["web_search", {"query": "ai"}]], "output": f"Found {FOUND}"},
            "say it again": {"calls": [], "output": f"As I said: {FOUND}"},
        },
        ["web_search"],
        template="chat",
    )
    cases = tool_cases(
        """\
- example: 0
  input:
    - {role: user, content: find it}
    - {role: assistant, content: ok}
    - {role: user, content: say it again}
  checks: [{kind: cites_url}]
""",
        ["web_search"],
    )
    [result] = await run_cases(app, owner, files, cases, lambda r: None, tools=["web_search"])
    assert result.failures == ["The reply doesn't cite a source it found."]


async def test_a_tool_outside_the_token_is_a_403_tool_error_and_the_run_completes(
    app, upstream_mock
):
    owner = await _owner(app)
    app.state.tools_http = search_http()
    up = ToolScript(
        upstream_mock,
        {"q": {"calls": [["web_search", {"query": "x"}]], "output": "I couldn't search."}},
    )
    files, _ = package(template="io", tools=["web_search"])  # the plan has it; the token not
    cases = tool_cases(
        "- {example: 0, input: q, checks: [{kind: contains, value: search}]}\n", ["calculator"]
    )
    [result] = await run_cases(app, owner, files, cases, lambda r: None, tools=["calculator"])
    assert result.passed  # the run still completed with an answer
    # the gateway refused the call (the token may not use web_search); the model saw that
    [refused] = [
        b for b in up.bodies[1]["messages"][-1]["content"] if b.get("type") == "tool_result"
    ]
    assert refused.get("is_error") is True


async def test_search_unavailable_raises_instead_of_failing_cases(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http(status=500)  # SearXNG down, and no Tavily key
    files = tool_package(
        upstream_mock,
        {"news": {"calls": [["web_search", {"query": "ai"}]], "output": "No search."}},
        ["web_search"],
    )
    cases = tool_cases(
        "- {example: 0, input: news, checks: [{kind: used_tool, tool: web_search}]}\n",
        ["web_search"],
    )
    seen: list[CaseResult] = []
    with pytest.raises(runner_mod.SearchUnavailable) as e:
        await run_cases(app, owner, files, cases, seen.append, tools=["web_search"])
    assert str(e.value) == "Web search wasn't available, so the tests couldn't run — try again."
    assert seen == []  # never reported as a failing case
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.revoked_at is not None


async def test_empty_search_is_not_an_outage(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http(empty=True)  # SearXNG answers 200 with no results
    files = tool_package(
        upstream_mock,
        {"news": {"calls": [["web_search", {"query": "zzz"}]], "output": "Nothing found."}},
        ["web_search"],
    )
    cases = tool_cases(
        "- {example: 0, input: news, checks: [{kind: contains, value: Nothing}]}\n",
        ["web_search"],
    )
    [result] = await run_cases(app, owner, files, cases, lambda r: None, tools=["web_search"])
    assert result.passed


async def test_search_recovered_later_in_the_case_is_not_an_outage(app, upstream_mock):
    owner = await _owner(app)
    app.state.tools_http = search_http(statuses=[500, 200])  # down once, then fine
    files = tool_package(
        upstream_mock,
        {
            "news": {
                "calls": [["web_search", {"query": "a"}], ["web_search", {"query": "b"}]],
                "output": "Found it.",
            }
        },
        ["web_search"],
    )
    cases = tool_cases(
        "- {example: 0, input: news, checks: [{kind: contains, value: Found}]}\n",
        ["web_search"],
    )
    [result] = await run_cases(app, owner, files, cases, lambda r: None, tools=["web_search"])
    assert result.passed


def test_attempt_timeout_allows_a_full_tool_run():
    assert runner_mod.ATTEMPT_TIMEOUT_S == 150


class SlowTurns(Upstream):
    """Every model call takes `delay` seconds."""

    def __init__(self, upstream_mock, delay: float) -> None:
        super().__init__(upstream_mock)
        self.delay = delay
        upstream_mock.handler = self.handle

    async def handle(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(self.delay)
        return self(request)


async def test_each_turn_of_a_chat_case_gets_the_whole_attempt_budget(
    app, upstream_mock, monkeypatch
):
    monkeypatch.setattr(runner_mod, "ATTEMPT_TIMEOUT_S", 0.5)
    owner = await _owner(app)
    SlowTurns(upstream_mock, 0.35)  # each turn > half the budget; two turns > all of it
    cases_yaml = """\
- example: 0
  input:
    - {role: user, content: Hi there}
    - {role: assistant, content: "Hello! How can I help?"}
    - {role: user, content: I want my money back}
  checks: [{kind: contains, value: order number}]
"""
    files, cases = package(cases_yaml)
    results, _ = await _run(app, owner, files, cases)
    assert results[0].passed, results[0].failures


def test_a_package_data_dir_is_replaced_by_the_volume(tmp_path):
    from zerolag.generate.runner import _mount_data

    package, volume = tmp_path / "package", tmp_path / "volume"
    (package / "data" / "sub").mkdir(parents=True)
    (package / "data" / "seed.txt").write_text("from the package")
    (package / "data" / "sub" / "keep.txt").write_text("from the package")
    (volume / "sub").mkdir(parents=True)
    (volume / "sub" / "keep.txt").write_text("already on the volume")
    _mount_data(package / "data", volume)
    assert (package / "data").is_symlink() and (package / "data").resolve() == volume.resolve()
    assert (volume / "seed.txt").read_text() == "from the package"
    assert (volume / "sub" / "keep.txt").read_text() == "already on the volume"
    _mount_data(package / "data", volume)  # again: the symlink is simply remade
    assert (package / "data").resolve() == volume.resolve()
