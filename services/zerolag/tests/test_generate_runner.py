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
from zerolag.builder.prd import PrdView
from zerolag.generate import runner as runner_mod
from zerolag.generate.cases import parse_cases
from zerolag.generate.runner import CapReached, CaseResult, StartFailed, run_cases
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
    assert r.to_dict() == {
        "index": 1,
        "input": "Order 123 never arrived",
        "passed": False,
        "flaky": False,
        "failures": ["The reply mentions 'refund', which it shouldn't"],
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
    assert str(exc.value) == "You've reached today's spend limit of $0.00. It resets at 00:00 UTC."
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
    assert made
    assert not any(Path(d).exists() for d in made)


async def test_agent_that_does_not_start_is_start_failed(app, upstream_mock):
    owner = await _owner(app)
    up = Upstream(upstream_mock)
    files, cases = package()
    files["app/main.py"] = "def create_app(:\n"
    with pytest.raises(StartFailed) as exc:
        await _run(app, owner, files, cases)
    assert str(exc.value).startswith("The agent didn't start")
    assert up.bodies == []
    async with app.state.sessionmaker() as s:
        [token] = (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner))).all()
    assert token.revoked_at is not None
    assert not [m for m in sys.modules if m.startswith("zl_agent_")]


async def test_health_failure_is_start_failed(app, upstream_mock):
    owner = await _owner(app)
    Upstream(upstream_mock)
    files, cases = package()
    files["app/api.py"] = files["app/api.py"].replace('{"status": "ok"}', "1 / 0")
    with pytest.raises(StartFailed) as exc:
        await _run(app, owner, files, cases)
    assert "/health" in str(exc.value)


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
    assert made and not any(Path(d).exists() for d in made)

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


async def test_shutdown_error_does_not_replace_cap_reached(app, upstream_mock):
    owner = await _owner(app, cap=Decimal(0))
    Upstream(upstream_mock)
    files, cases = package()
    main = files["app/main.py"]
    assert "            await model.close()\n" in main
    files["app/main.py"] = main.replace(
        "            await model.close()\n",
        "            await model.close()\n            raise RuntimeError('shutdown')\n",
    )
    with pytest.raises(CapReached):
        await _run(app, owner, files, cases)
    assert (await _token(app, owner)).revoked_at is not None


@pytest.mark.parametrize("template", ["chat", "io"])
def test_template_error_wording_is_what_cap_detection_reads(template):
    # CapReached detection reads the run error the template writes for a gateway refusal.
    source = (TEMPLATES / template / "skeleton" / "app" / "model.py").read_text()
    assert 'f"The model call failed ({e.status_code}): {_message(e)}"' in source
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
