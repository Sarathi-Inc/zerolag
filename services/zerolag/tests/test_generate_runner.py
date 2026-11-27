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
