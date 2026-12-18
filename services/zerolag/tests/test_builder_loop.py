import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.builder.capabilities import capabilities, capability_text
from zerolag.builder.loop import (
    ERROR_MESSAGE,
    GAVE_UP_MESSAGE,
    PLAN_MESSAGE,
    BusyError,
    run_turn,
)
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.builder.prompt import system_prompt
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, issue_token

PW = "correct-horse-battery"
BUILDER_MODEL = "anthropic/claude-sonnet-5-5"


def prd_input(**over) -> dict:
    d = {
        "name": "FAQ bot",
        "job": "Answers customer questions about opening hours.",
        "template": "chat",
        "input": "A customer question",
        "output": "A short answer",
        "rules": ["Be brief"],
        "outOfScope": ["Refunds"],
        "tone": "Friendly",
        "examples": [
            {"input": f"When do you open on day {i}?", "checks": ["contains: 9am"]}
            for i in range(3)
        ],
        "complexity": {"userFacing": True},
    }
    d.update(over)
    return d


def _msg(content: list[dict], stop: str = "tool_use") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }


_n = 0


def tool(name: str, inp: dict) -> dict:
    global _n
    _n += 1
    return {"type": "tool_use", "id": f"toolu_{_n}", "name": name, "input": inp}


def text(t: str) -> dict:
    return {"type": "text", "text": t}


QUESTION = {
    "question": "Who will use it?",
    "options": [{"id": "a", "label": "Customers"}, {"id": "b", "label": "Staff"}],
    "allow_other": True,
}
DECLINE = {
    "explanation": "I can't build that yet. Departments and sharing aren't available.",
    "not_yet": [
        "Organisations, departments and sharing",
        "Finding new skills on its own",
    ],
    "closest_version": "I can build an agent you paste an email into that drafts a reply. "
    "Want that?",
}
SUMMARY = {"intro": "Here's what I understood:", "items": ["Answers FAQs", "Friendly tone"]}


class Script:
    """Scripts upstream Anthropic replies in order and records each request body."""

    def __init__(self, upstream_mock, *responses):
        self.responses = list(responses)
        self.bodies: list[dict] = []
        upstream_mock.handler = self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        r = self.responses.pop(0) if self.responses else _msg([text("done")], "end_turn")
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)


async def _project(app, status="conversing", cap: Decimal | None = None) -> tuple[str, str]:
    async with app.state.sessionmaker() as s:
        user = User(email=f"{uuid4().hex}@example.com", password_hash="x")
        user.daily_cap_usd = cap
        s.add(user)
        await s.flush()
        p = Project(owner_id=user.id, title="FAQ", prompt="An FAQ bot", status=status)
        s.add(p)
        await s.commit()
        return user.id, p.id


async def _turn(app, project_id: str, user_text: str) -> Project:
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, project_id)
        return await run_turn(app, s, p, user_text)


async def _versions(app, project_id: str) -> list[PrdVersion]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(PrdVersion).where(PrdVersion.project_id == project_id).order_by("version")
        )
        return list(rows.all())


async def _fresh(app, project_id: str) -> Project:
    async with app.state.sessionmaker() as s:
        return await s.get(Project, project_id)


async def test_turn_asks_question_and_stops(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(upstream_mock, _msg([text("Thanks!"), tool("ask_question", QUESTION)]))
    p = await _turn(app, pid, "An FAQ bot for my cafe")
    assert len(script.bodies) == 1
    body = script.bodies[0]
    assert body["max_tokens"] == 4000
    assert body["model"] == "claude-sonnet-5-5"  # the gateway rewrote the catalog id
    assert {t["name"] for t in body["tools"]} == {
        "ask_question",
        "show_summary",
        "submit_prd",
        "list_knowledge",
        "list_connections",
        "list_agents",
        "list_skills",
        "submit_member_plan",
        "decline_out_of_scope",
    }
    assert p.status == "conversing"
    assert [m["role"] for m in p.messages] == ["user", "assistant", "assistant"]
    assert p.messages[0]["text"] == "An FAQ bot for my cafe"
    assert p.messages[1]["text"] == "Thanks!"
    q = p.messages[2]["question"]
    assert q["text"] == "Who will use it?"
    assert q["options"] == QUESTION["options"]
    stored = await _fresh(app, pid)
    assert stored.messages == p.messages


async def test_answer_continues_transcript_with_tool_result(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([tool("ask_question", QUESTION)]),
        _msg([text("Got it.")], "end_turn"),
    )
    await _turn(app, pid, "An FAQ bot")
    p = await _turn(app, pid, "Customers")
    second = script.bodies[1]["messages"]
    asked = second[1]["content"][0]
    assert asked["type"] == "tool_use"
    reply = second[2]
    assert reply["role"] == "user"
    assert reply["content"][0] == {
        "type": "tool_result",
        "tool_use_id": asked["id"],
        "content": "Waiting for the person's answer.",
    }
    assert reply["content"][-1] == {"type": "text", "text": "Customers"}
    assert p.messages[-1]["text"] == "Got it."
    assert p.messages[1]["question"]["answer"] == "a"


async def test_summary_then_question(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([tool("show_summary", SUMMARY)]),
        _msg([tool("ask_question", QUESTION)]),
    )
    p = await _turn(app, pid, "An FAQ bot")
    assert len(script.bodies) == 2
    result = script.bodies[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["content"] == "shown"
    summary, question = p.messages[1], p.messages[2]
    assert summary["text"] == "Here's what I understood:"
    assert summary["checklist"] == ["Answers FAQs", "Friendly tone"]
    assert question["question"]["text"] == "Who will use it?"
    assert p.status == "conversing"


async def test_submit_valid_prd_sets_prd_state(app, upstream_mock):
    _, pid = await _project(app)
    Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
    p = await _turn(app, pid, "An FAQ bot")
    assert p.status == "prd"
    assert p.messages[-1]["text"] == PLAN_MESSAGE
    assert PLAN_MESSAGE == "Here's the plan. Have a look and approve it, or ask for changes."
    [v] = await _versions(app, pid)
    assert v.version == 1
    view = PrdView.model_validate(v.data)
    assert view.version == 1 and view.changed == []
    assert view.model_tier.tier == "small"
    assert "outOfScope" in v.data and "modelTier" in v.data


async def test_invalid_prd_retried_then_gives_up(app, upstream_mock):
    _, pid = await _project(app)
    bad = prd_input(widgets=["web_search"])
    script = Script(upstream_mock, *[_msg([tool("submit_prd", bad)]) for _ in range(6)])
    p = await _turn(app, pid, "An FAQ bot")
    assert len(script.bodies) == 3
    errors = [b["messages"][-1]["content"][0] for b in script.bodies[1:]]
    assert all(e["type"] == "tool_result" and e["is_error"] for e in errors)
    assert p.messages[-1]["text"] == GAVE_UP_MESSAGE
    assert GAVE_UP_MESSAGE == "I couldn't put the plan together — try rephrasing what you need."
    assert p.status == "conversing"
    assert await _versions(app, pid) == []


async def test_call_limit_is_six(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(upstream_mock, *[_msg([tool("show_summary", SUMMARY)]) for _ in range(10)])
    p = await _turn(app, pid, "An FAQ bot")
    assert len(script.bodies) == 6
    assert p.messages[-1]["text"] == GAVE_UP_MESSAGE


async def test_change_request_creates_v2_with_changed(app, upstream_mock):
    _, pid = await _project(app)
    Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input())]),
        _msg([tool("submit_prd", prd_input(tone="Formal", rules=["Be brief", "No slang"]))]),
    )
    await _turn(app, pid, "An FAQ bot")
    p = await _turn(app, pid, "Make it formal and ban slang")
    assert p.status == "prd"
    v1, v2 = await _versions(app, pid)
    view = PrdView.model_validate(v2.data)
    assert view.version == 2
    assert view.changed == ["rules", "tone"]
    assert PrdView.model_validate(v1.data).tone == "Friendly"


async def test_out_of_scope_reply_creates_no_prd(app, upstream_mock):
    _, pid = await _project(app)
    decline = (
        "I can't build that yet. I can build chat agents and one-shot input → output agents. "
        "Sending email on a schedule arrives in Level 5. I can build a version that drafts "
        "the reply for you to send."
    )
    script = Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input())]),
        _msg([text(decline)], "end_turn"),
    )
    await _turn(app, pid, "An FAQ bot")
    p = await _turn(app, pid, "Also make it email customers every Monday")
    assert p.messages[-1]["text"] == decline
    assert p.status == "prd"
    assert len(await _versions(app, pid)) == 1
    assert "Not yet:" in script.bodies[1]["system"]


async def test_daily_cap_message(app, upstream_mock):
    owner_id, pid = await _project(app, cap=Decimal("1.00"))
    async with app.state.sessionmaker() as s:
        _, dev = await issue_token(s, owner_id, "dev", "laptop")
        s.add(
            UsageEvent(
                owner_id=owner_id,
                token_id=dev.id,
                model_id=BUILDER_MODEL,
                cost_usd=Decimal("1.00"),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=datetime.now(UTC),
            )
        )
        await s.commit()
    script = Script(upstream_mock)
    p = await _turn(app, pid, "An FAQ bot")
    assert script.bodies == []  # the gateway refused it before upstream
    prefix = "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on "
    assert p.messages[0]["text"] == "An FAQ bot"
    assert p.messages[-1]["text"].startswith(prefix) and len(p.messages) == 2
    assert p.status == "conversing"
    stored = await _fresh(app, pid)
    assert stored.messages[-1]["text"] == p.messages[-1]["text"]


async def test_upstream_429_is_not_the_cap_message(app, upstream_mock):
    _, pid = await _project(app)
    Script(
        upstream_mock,
        httpx.Response(429, json={"type": "error", "error": {"type": "rate_limit_error"}}),
    )
    p = await _turn(app, pid, "An FAQ bot")
    assert p.messages[-1]["text"] == ERROR_MESSAGE


async def test_gateway_error_message(app, upstream_mock):
    _, pid = await _project(app, status="prd")
    Script(upstream_mock, httpx.Response(500, json={"type": "error", "error": {}}))
    p = await _turn(app, pid, "Make it formal")
    assert ERROR_MESSAGE == "Something went wrong on my side — try again."
    assert [m["text"] for m in p.messages] == ["Make it formal", ERROR_MESSAGE]
    assert p.status == "prd"
    # the failed turn leaves a transcript the next turn can continue
    script = Script(upstream_mock, _msg([text("Sure.")], "end_turn"))
    p = await _turn(app, pid, "Hello again")
    [user] = script.bodies[0]["messages"]
    assert user["role"] == "user"
    assert [c["text"] for c in user["content"]] == ["Make it formal", "Hello again"]
    assert p.messages[-1]["text"] == "Sure."


async def test_builder_token_revoked_after_turn(app, upstream_mock):
    owner_id, pid = await _project(app)
    keys = []

    def handler(request):
        keys.append(request.headers.get("x-api-key"))
        return httpx.Response(200, json=_msg([text("Hi")], "end_turn"))

    upstream_mock.handler = handler
    await _turn(app, pid, "An FAQ bot")
    async with app.state.sessionmaker() as s:
        [tok] = (await s.scalars(select(ModelToken))).all()
    assert tok.purpose == "builder" and tok.owner_id == owner_id
    assert tok.name == "Builder session"
    assert tok.revoked_at is not None
    assert tok.last_used_at is not None  # the gateway authenticated it
    assert keys == ["test-upstream-key"]  # the provider key, never the zlm_ token


async def test_builder_token_revoked_after_failed_turn(app, upstream_mock):
    _, pid = await _project(app)
    Script(upstream_mock, httpx.Response(500, json={}))
    await _turn(app, pid, "An FAQ bot")
    async with app.state.sessionmaker() as s:
        [tok] = (await s.scalars(select(ModelToken))).all()
    assert tok.revoked_at is not None


async def test_builder_tokens_hidden_from_list(app, upstream_mock):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/api/auth/signup", json={"email": "t@example.com", "password": PW})
        assert r.status_code == 201
        owner_id = r.json()["id"]
        async with app.state.sessionmaker() as s:
            p = Project(owner_id=owner_id, title="x", prompt="x")
            s.add(p)
            await s.commit()
        Script(upstream_mock, _msg([text("Hi")], "end_turn"))
        await _turn(app, p.id, "hello")
        assert (await c.post("/api/model-tokens", json={"name": "laptop"})).status_code == 201
        listed = (await c.get("/api/model-tokens")).json()
        assert [t["purpose"] for t in listed] == ["dev"]
        async with app.state.sessionmaker() as s:
            builder = await s.scalar(select(ModelToken).where(ModelToken.purpose == "builder"))
        assert (await c.delete(f"/api/model-tokens/{builder.id}")).status_code == 404


async def test_builder_spend_metered(app, upstream_mock):
    owner_id, pid = await _project(app)
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    await _turn(app, pid, "An FAQ bot")
    async with app.state.sessionmaker() as s:
        [ev] = (await s.scalars(select(UsageEvent))).all()
    assert ev.owner_id == owner_id
    assert ev.model_id == BUILDER_MODEL
    assert ev.cost_usd > 0


async def test_concurrent_turn_rejected(app, upstream_mock):
    _, pid = await _project(app)
    gate = asyncio.Event()
    calls = []

    async def slow_upstream(request):
        calls.append(request)
        await gate.wait()
        return httpx.Response(200, json=_msg([tool("ask_question", QUESTION)]))

    upstream_mock.client._transport = httpx.MockTransport(slow_upstream)
    first = asyncio.create_task(_turn(app, pid, "An FAQ bot"))
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls
    with pytest.raises(BusyError):
        await _turn(app, pid, "An FAQ bot")
    gate.set()
    p = await first
    assert len(calls) == 1
    assert [m["role"] for m in p.messages] == ["user", "assistant"]
    # once the first turn is done, the next one runs
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    upstream_mock.client._transport = httpx.MockTransport(upstream_mock._dispatch)
    p = await _turn(app, pid, "Customers")
    assert p.messages[-1]["text"] == "ok"


async def test_turn_refused_when_approved(app, upstream_mock):
    from zerolag.builder.loop import WrongStateError

    _, pid = await _project(app, status="approved")
    script = Script(upstream_mock)
    with pytest.raises(WrongStateError):
        await _turn(app, pid, "change it")
    assert script.bodies == []


def test_system_prompt_contains_capabilities(app):
    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    assert caps in prompt
    assert "Zerolag" in prompt
    assert "I can't build that yet." in prompt
    for name in ("ask_question", "show_summary", "submit_prd", "decline_out_of_scope"):
        assert name in prompt


def test_system_prompt_lists_the_tool_library_from_the_registry(app):
    from zerolag.builder.prd import TOOL_WORDS
    from zerolag.tools.registry import REGISTRY

    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    assert "Level 7" in prompt and "Level 5)" not in prompt
    for name, tool in REGISTRY.items():
        if name in (
            "apps_list",
            "app_actions",
            "app_run",
            "app_propose",
            "approval_status",
            "browser_task",
            "browser_status",
        ):
            assert name not in prompt  # the builder doesn't offer app or browser tools yet
            continue
        assert f"- {name} ({TOOL_WORDS[name]}): {tool.description}" in prompt
    assert "tools:" in prompt  # how to put them in the plan


async def test_system_prompt_sent_with_capabilities(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(upstream_mock, _msg([text("Hi")], "end_turn"))
    await _turn(app, pid, "An FAQ bot")
    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    assert caps in script.bodies[0]["system"]


async def test_empty_text_block_not_stored(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([text(""), text("  "), tool("ask_question", QUESTION)]),
        _msg([text("Got it.")], "end_turn"),
    )
    p = await _turn(app, pid, "An FAQ bot")
    assert [m["role"] for m in p.messages] == ["user", "assistant"]
    await _turn(app, pid, "Customers")
    for message in script.bodies[1]["messages"]:
        for block in message["content"]:
            if block["type"] == "text":
                assert block["text"].strip()


async def test_unknown_exception_becomes_error_message(app, upstream_mock, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("tier lookup failed")

    monkeypatch.setattr("zerolag.builder.tools.tier_for", boom)
    _, pid = await _project(app)
    Script(upstream_mock, _msg([tool("show_summary", SUMMARY), tool("submit_prd", prd_input())]))
    p = await _turn(app, pid, "An FAQ bot")
    assert [m["text"] for m in p.messages] == ["An FAQ bot", ERROR_MESSAGE]
    assert p.status == "conversing"
    assert await _versions(app, pid) == []
    stored = await _fresh(app, pid)
    assert [m["text"] for m in stored.messages] == ["An FAQ bot", ERROR_MESSAGE]
    # the rolled-back turn left a transcript the next turn can continue
    script = Script(upstream_mock, _msg([text("Sure.")], "end_turn"))
    await _turn(app, pid, "Try again")
    [user] = script.bodies[0]["messages"]
    assert [c["text"] for c in user["content"]] == ["An FAQ bot", "Try again"]


async def test_failing_commit_never_escapes(app, upstream_mock):
    _, pid = await _project(app)
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    async with app.state.sessionmaker() as s:
        p = await s.get(Project, pid)
        real_commit = s.commit
        commits = 0

        async def flaky_commit():
            nonlocal commits
            commits += 1
            if commits > 1:
                raise RuntimeError("database went away")
            await real_commit()

        s.commit = flaky_commit
        p = await run_turn(app, s, p, "An FAQ bot")
        assert [m["text"] for m in p.messages] == ["An FAQ bot", ERROR_MESSAGE]
        assert p.status == "conversing"
    stored = await _fresh(app, pid)
    assert [m["text"] for m in stored.messages] == ["An FAQ bot"]


def _expected_decline(app, explanation, names, closest) -> str:
    c = capabilities(app.state.catalog, app.state.provider_keys)
    not_yet = [f"- {n.feature} ({n.level})" for n in c.not_yet if n.feature in names]
    return "\n".join(
        [
            explanation,
            "",
            "**What I can build today:**",
            f"- {c.can_build}",
            f"- {c.tools}",
            f"- {c.knowledge}",
            f"- {c.employees}",
            f"- {c.teams}",
            f"- {c.checked}",
            f"- {c.use}",
            f"- {c.history}",
            f"- Models: {', '.join(c.models)}",
            "",
            "**Not yet:**",
            *not_yet,
            "",
            closest,
        ]
    )


async def test_decline_renders_exact_capability_list(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(upstream_mock, _msg([tool("decline_out_of_scope", DECLINE)]))
    p = await _turn(app, pid, "Remember every customer across chats")
    assert len(script.bodies) == 1
    assert [m["role"] for m in p.messages] == ["user", "assistant"]
    rendered = p.messages[-1]["text"]
    expected = _expected_decline(
        app, DECLINE["explanation"], DECLINE["not_yet"], DECLINE["closest_version"]
    )
    assert rendered == expected
    c = capabilities(app.state.catalog, app.state.provider_keys)
    assert c.models and f"- Models: {', '.join(c.models)}" in rendered
    # only the named items, in capabilities() order (Level 10 before a later release)
    assert rendered.index("Organisations, departments and sharing (Level 10)") < rendered.index(
        "Finding new skills on its own (a later release)"
    )
    assert "Improving and rolling back on its own" not in rendered
    assert "Level 7" not in rendered and "Voice agents" not in rendered
    assert p.status == "conversing"
    assert await _versions(app, pid) == []


def test_decline_schema_lists_not_yet_features(app):
    from zerolag.builder.tools import TOOLS

    [decline] = [t for t in TOOLS if t["name"] == "decline_out_of_scope"]
    items = decline["input_schema"]["properties"]["not_yet"]["items"]
    features = [n.feature for n in capabilities(app.state.catalog, app.state.provider_keys).not_yet]
    assert items["enum"] == features
    assert decline["input_schema"]["required"] == ["explanation", "not_yet", "closest_version"]


async def test_decline_unknown_not_yet_is_error_then_retry(app, upstream_mock):
    _, pid = await _project(app)
    bad = {**DECLINE, "not_yet": ["Gmail access"]}
    script = Script(
        upstream_mock,
        _msg([tool("decline_out_of_scope", bad)]),
        _msg([tool("decline_out_of_scope", DECLINE)]),
    )
    p = await _turn(app, pid, "Remember every customer")
    assert len(script.bodies) == 2
    err = script.bodies[1]["messages"][-1]["content"][0]
    assert err["type"] == "tool_result" and err["is_error"] is True
    assert "Gmail access" in err["content"]
    for n in capabilities(app.state.catalog, app.state.provider_keys).not_yet:
        assert n.feature in err["content"]
    assert [m["role"] for m in p.messages] == ["user", "assistant"]
    assert p.messages[-1]["text"].startswith("I can't build that yet.")


async def test_decline_invalid_retried_at_most_twice(app, upstream_mock):
    _, pid = await _project(app)
    bad = {**DECLINE, "not_yet": ["Gmail access"]}
    script = Script(upstream_mock, *[_msg([tool("decline_out_of_scope", bad)]) for _ in range(6)])
    p = await _turn(app, pid, "Remember every customer")
    assert len(script.bodies) == 3
    assert p.messages[-1]["text"] == GAVE_UP_MESSAGE


@pytest.mark.parametrize(
    "over",
    [
        {"not_yet": []},
        {"not_yet": ["Voice agents"] * 5},
        {"explanation": "Sorry, no."},
        {"closest_version": "I can build a drafting agent."},
    ],
)
async def test_decline_input_validated(app, upstream_mock, over):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([tool("decline_out_of_scope", {**DECLINE, **over})]),
        _msg([text("ok")], "end_turn"),
    )
    await _turn(app, pid, "Remember every customer")
    err = script.bodies[1]["messages"][-1]["content"][0]
    assert err["is_error"] is True


async def test_decline_in_prd_state_keeps_plan_and_transcript_valid(app, upstream_mock):
    _, pid = await _project(app)
    script = Script(
        upstream_mock,
        _msg([tool("submit_prd", prd_input())]),
        _msg([text("Sorry."), tool("decline_out_of_scope", DECLINE)]),
        _msg([text("Sure.")], "end_turn"),
    )
    await _turn(app, pid, "An FAQ bot")
    p = await _turn(app, pid, "Also make it read my Gmail")
    assert p.status == "prd"
    assert len(await _versions(app, pid)) == 1
    assert p.messages[-1]["text"].startswith(DECLINE["explanation"])
    p = await _turn(app, pid, "OK, the drafting version then")
    msgs = script.bodies[2]["messages"]
    declined = msgs[-2]["content"][-1]
    assert declined["type"] == "tool_use" and declined["name"] == "decline_out_of_scope"
    last = msgs[-1]
    assert last["role"] == "user"
    assert last["content"][0] == {
        "type": "tool_result",
        "tool_use_id": declined["id"],
        "content": "Shown to the person; waiting for their reply.",
    }
    assert last["content"][-1] == {"type": "text", "text": "OK, the drafting version then"}
    assert p.messages[-1]["text"] == "Sure."


def test_system_prompt_says_when_to_choose_task(app):
    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    for phrase in (
        '"task" for work that is clearly long',
        "deep research",
        "for each of these",
        "about 2 minutes or 10 tool calls",
        "research",
        "batch",
        "one short summary of all the items",
        "at least one tool",
        "never above the maximums",
        "only the restart and stop test cases are added later",
    ):
        assert phrase in prompt, phrase


def test_system_prompt_states_task_limits_from_the_plan_model(app):
    from zerolag.builder.prd import TaskLimits, TaskPlan

    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    prompt = system_prompt(caps)
    for model, field, key in (
        (TaskLimits, "time_minutes", "limits.timeMinutes"),
        (TaskLimits, "tool_calls", "limits.toolCalls"),
        (TaskLimits, "cost_usd", "limits.costUsd"),
        (TaskPlan, "concurrency", "concurrency"),
        (TaskPlan, "item_concurrency", "itemConcurrency"),
    ):
        info = model.model_fields[field]
        ge = next(m.ge for m in info.metadata if hasattr(m, "ge"))
        le = next(m.le for m in info.metadata if hasattr(m, "le"))
        assert f"{key} {ge:g} to {le:g} (default {info.default:g})" in prompt
    assert "limits.timeMinutes 1 to 240 (default 30)" in prompt
    assert "limits.costUsd 0.01 to 20 (default 2)" in prompt
    assert "still needs 3 to 5 small, realistic examples" in prompt


def test_builder_prompt_and_tools_mention_no_app_tools_yet():
    import json

    from zerolag.builder.tools import TOOLS

    text = system_prompt("CAPS") + json.dumps(TOOLS)
    for name in ("apps_list", "app_actions", "app_run", "app_propose", "approval_status"):
        assert name not in text
