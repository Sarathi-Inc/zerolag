"""POST /tools/{name}: auth, allowed tools, limits, the daily cap and metering."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from test_commit_before_response import ProbeOnResponse
from test_proxy import _body

from zerolag.accounts.models import User
from zerolag.proxy.limits import spent_today
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken, issue_token
from zerolag.tools import registry
from zerolag.tools import routes as tool_routes
from zerolag.tools.models import ToolEvent
from zerolag.tools.public_fetch import default_client_factory
from zerolag.tools.registry import REGISTRY, ToolDef, ToolResult
from zerolag.tools.search import TAVILY_URL

CAP_SENTENCE = "You've reached your daily spending limit of ${:.2f}. It renews at "
RUN_SENTENCE = "This run has used its 10 tool calls."
MINUTE_SENTENCE = "This agent is making too many tool calls — slow down."
TAVILY_KEY = "tvly-SECRET-never-shown"


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _token(
    app,
    purpose="dev",
    *,
    email="a@example.com",
    tools=None,
    agent_id=None,
    cap=None,
    created_at=None,
):
    """A user (made on first use of the email) and a token; returns (plaintext, token row)."""
    async with app.state.sessionmaker() as s:
        user = await s.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email, password_hash="x", daily_cap_usd=cap)
            s.add(user)
            await s.flush()
        plaintext, row = await issue_token(s, user.id, purpose, "t", agent_id=agent_id, tools=tools)
        if created_at is not None:
            row.created_at = created_at
        await s.commit()
        return plaintext, row


def _auth(plaintext: str, run_id: str | None = None) -> dict:
    h = {"Authorization": f"Bearer {plaintext}"}
    if run_id is not None:
        h["X-Zerolag-Run-Id"] = run_id
    return h


async def _call(c, plaintext, name="calculator", body=None, run_id=None):
    if body is None:
        body = {"expression": "2+3*4"}
    return await c.post(f"/tools/{name}", json=body, headers=_auth(plaintext, run_id))


async def _events(app, **where) -> list[ToolEvent]:
    async with app.state.sessionmaker() as s:
        stmt = select(ToolEvent).order_by(ToolEvent.created_at)
        for k, v in where.items():
            stmt = stmt.where(getattr(ToolEvent, k) == v)
        return list((await s.scalars(stmt)).all())


async def _seed_tool_events(app, token: ModelToken, n: int, *, run_id=None, cost="0", status="ok"):
    async with app.state.sessionmaker() as s:
        s.add_all(
            ToolEvent(
                owner_id=token.owner_id,
                agent_id=token.agent_id,
                token_id=token.id,
                tool="calculator",
                run_id=run_id,
                status=status,
                cost_usd=Decimal(cost),
                latency_ms=1,
            )
            for _ in range(n)
        )
        await s.commit()


async def _seed_model_spend(app, token: ModelToken, cost: str):
    async with app.state.sessionmaker() as s:
        s.add(
            UsageEvent(
                owner_id=token.owner_id,
                agent_id=token.agent_id,
                token_id=token.id,
                model_id="anthropic/claude-haiku-5-5",
                cost_usd=Decimal(cost),
                status_code=200,
                latency_ms=1,
                streamed=False,
            )
        )
        await s.commit()


def _search_http(searxng_status=500):
    """A tools http factory: SearXNG answers `searxng_status`; Tavily answers one result."""

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(TAVILY_URL):
            return httpx.Response(
                200,
                json={"results": [{"title": "T", "url": "https://t.example/", "content": "s"}]},
            )
        return httpx.Response(searxng_status, json={"results": []})

    return lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)


def _with_tavily(app, searxng_status=500):
    app.state.settings = app.state.settings.model_copy(
        update={"tavily_api_key": SecretStr(TAVILY_KEY)}
    )
    app.state.tools_http = _search_http(searxng_status)


# --- the happy path and the response shape -------------------------------------------


async def test_dev_token_calls_calculator_and_records_event(app):
    plaintext, tok = await _token(app)
    async with _client(app) as c:
        r = await _call(c, plaintext, run_id="run_1")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["result"] == {"result": 14}
    assert j["cost_usd"] == 0 and isinstance(j["latency_ms"], int)
    assert "error" not in j
    [ev] = await _events(app)
    assert ev.id.startswith("tev_")
    assert (ev.owner_id, ev.token_id, ev.tool, ev.run_id, ev.status) == (
        tok.owner_id,
        tok.id,
        "calculator",
        "run_1",
        "ok",
    )
    assert ev.cost_usd == Decimal(0) and ev.provider is None


async def test_dev_token_may_call_every_tool(app):
    plaintext, _ = await _token(app)
    seen = {}

    async def fake(data, ctx):
        return ToolResult(ok=True, result={"echo": data})

    async with _client(app) as c:
        for name, tool in list(REGISTRY.items()):
            with pytest.MonkeyPatch.context() as mp:
                mp.setitem(REGISTRY, name, ToolDef(name, "x", tool.input_schema, fake))
                body = {
                    "web_search": {"query": "q"},
                    "read_page": {"url": "https://example.com"},
                    "fetch_json": {"url": "https://example.com"},
                    "calculator": {"expression": "1"},
                    "datetime_now": {},
                    "knowledge_search": {"query": "q"},
                    "apps_list": {},
                    "app_actions": {"app": "gmail"},
                    "app_run": {"app": "gmail", "action": "GMAIL_FETCH_EMAILS"},
                    "app_propose": {
                        "summary": "s",
                        "actions": [{"app": "gmail", "action": "GMAIL_FETCH_EMAILS"}],
                    },
                    "approval_status": {"approval_id": "apr_x"},
                    "browser_task": {"goal": "g"},
                    "browser_status": {"run_id": "brw_x"},
                }[name]
                seen[name] = (await _call(c, plaintext, name, body)).status_code
    assert set(seen) == {
        "web_search",
        "read_page",
        "fetch_json",
        "calculator",
        "datetime_now",
        "knowledge_search",
        "apps_list",
        "app_actions",
        "app_run",
        "app_propose",
        "approval_status",
        "browser_task",
        "browser_status",
    }
    assert all(code == 200 for code in seen.values()), seen


async def test_tool_failure_is_ok_false_http_200_and_recorded_as_error(app):
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        r = await _call(c, plaintext, body={"expression": "9**9**9"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False and j["error"] == "That number is too large."
    assert "result" not in j
    [ev] = await _events(app)
    assert ev.status == "error"


async def test_tool_timeout_is_a_plain_error(app, monkeypatch):
    plaintext, _ = await _token(app)

    async def slow(data, ctx):
        await asyncio.sleep(5)
        return ToolResult(ok=True, result={})

    calc = REGISTRY["calculator"]
    monkeypatch.setitem(
        REGISTRY, "calculator", ToolDef("calculator", "x", calc.input_schema, slow, timeout_s=0.05)
    )
    async with _client(app) as c:
        r = await _call(c, plaintext)
    assert r.status_code == 200
    assert r.json()["ok"] is False and r.json()["error"] == "The tool took too long."
    [ev] = await _events(app)
    assert ev.status == "error"


async def test_tool_crash_is_a_plain_error_not_a_500(app, monkeypatch):
    plaintext, _ = await _token(app)

    async def boom(data, ctx):
        raise RuntimeError("secret detail http://10.0.0.1/")

    calc = REGISTRY["calculator"]
    monkeypatch.setitem(REGISTRY, "calculator", ToolDef("calculator", "x", calc.input_schema, boom))
    async with _client(app) as c:
        r = await _call(c, plaintext)
    assert r.status_code == 200
    assert r.json() == {
        "ok": False,
        "error": "The tool didn't work.",
        "cost_usd": 0,
        "latency_ms": r.json()["latency_ms"],
    }
    assert "secret" not in r.text


async def test_tools_get_a_context_with_a_no_env_proxy_client(app, monkeypatch):
    seen = {}

    async def spy(data, ctx):
        seen["ctx"] = ctx
        return ToolResult(ok=True, result={})

    calc = REGISTRY["calculator"]
    monkeypatch.setitem(REGISTRY, "calculator", ToolDef("calculator", "x", calc.input_schema, spy))
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        assert (await _call(c, plaintext)).status_code == 200
    ctx = seen["ctx"]
    assert ctx.http is app.state.tools_http is tool_routes.tool_http
    assert ctx.settings is app.state.settings
    # The default factory never honours HTTP(S)_PROXY from the environment.
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    for client in (tool_routes.tool_http(), tool_routes.tool_http(timeout=3)):
        assert client.trust_env is False
        assert client.follow_redirects is False
        await client.aclose()
    async with tool_routes.tool_http(timeout=3) as client:
        assert client.timeout == httpx.Timeout(3)
    assert ctx.resolver is None  # the system resolver; public fetches pin the checked IP
    # Public pages use public_fetch's IP-pinned, no-env-proxy client, never ctx.http.
    assert getattr(ctx, "public_http", default_client_factory) is default_client_factory


async def test_empty_body_is_an_empty_input(app):
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        r = await c.post("/tools/datetime_now", headers=_auth(plaintext))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["result"]["timezone"] == "UTC"


# --- check order, each with its exact status and sentence ------------------------------


async def test_1_bad_or_missing_token_is_401(app):
    expired, _ = await _token(app, "builder", created_at=datetime.now(UTC) - timedelta(minutes=16))
    revoked, rtok = await _token(app)
    async with app.state.sessionmaker() as s:
        (await s.get(ModelToken, rtok.id)).revoked_at = datetime.now(UTC)
        await s.commit()
    async with _client(app) as c:
        for headers in (
            {},
            {"Authorization": "Bearer nope"},
            {"Authorization": "Bearer zlm_unknown"},
            _auth(expired),
            _auth(revoked),
        ):
            # An unknown tool still answers 401 first: nothing is revealed without a token.
            for name in ("calculator", "no_such_tool"):
                r = await c.post(f"/tools/{name}", json={"expression": "1"}, headers=headers)
                assert r.status_code == 401, (headers, name)
                assert r.json()["ok"] is False and r.json()["error"]
    assert await _events(app) == []


async def test_2_unknown_tool_is_404(app):
    plaintext, _ = await _token(app, "builder")  # not allowed anything, but 404 comes first
    async with _client(app) as c:
        r = await _call(c, plaintext, "send_email", {"bad": 1})
    assert r.status_code == 404
    assert r.json()["error"] == "There's no tool called send_email."
    assert r.json()["ok"] is False


async def test_3_builder_token_may_call_no_tool(app):
    plaintext, _ = await _token(app, "builder")
    async with _client(app) as c:
        r = await _call(c, plaintext, body={"nope": 1})  # 403 before input checks
    assert r.status_code == 403
    assert r.json()["error"] == "This agent isn't set up to use calculator."


async def test_3_preview_token_only_its_list(app):
    listed, _ = await _token(app, "preview", tools=["calculator"], agent_id="agt_1")
    unlisted, _ = await _token(app, "preview", agent_id="agt_1")  # null list -> none
    agent, _ = await _token(app, "agent", tools=["calculator"], agent_id="agt_1")
    async with _client(app) as c:
        assert (await _call(c, listed)).json()["result"] == {"result": 14}
        r = await _call(c, listed, "web_search", {"query": "x"})
        assert r.status_code == 403
        assert r.json()["error"] == "This agent isn't set up to use web_search."
        r = await _call(c, unlisted)
        assert r.status_code == 403
        assert r.json()["error"] == "This agent isn't set up to use calculator."
        assert (await _call(c, agent)).status_code == 200
        assert (await _call(c, agent, "read_page", {"url": "x"})).status_code == 403
    assert [e.status for e in await _events(app)] == ["ok", "ok"]


async def test_4_bad_input_is_422_with_the_sentence(app):
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        r = await _call(c, plaintext, body={"expression": "1", "extra": 2})
        assert r.status_code == 422
        assert r.json()["ok"] is False
        assert r.json()["error"] == (
            "Additional properties are not allowed ('extra' was unexpected)."
        )
        r = await _call(c, plaintext, body={"expression": "x" * 201})
        assert r.status_code == 422 and r.json()["error"] == "expression: is too long."
        for raw in (b"not json", b"[1, 2]", b'"s"'):
            r = await c.post(
                "/tools/calculator",
                content=raw,
                headers={**_auth(plaintext), "Content-Type": "application/json"},
            )
            assert r.status_code == 422, raw
            assert r.json()["error"] == "The input must be a JSON object."
        for bad in ("", "a" * 65, "has space", "a.b", "a/b"):
            r = await _call(c, plaintext, run_id=bad)
            assert r.status_code == 422, bad
            assert r.json()["error"] == (
                "X-Zerolag-Run-Id must be 1 to 64 letters, digits, '-' or '_'."
            )
    assert await _events(app) == []


async def test_5_eleventh_call_in_a_run_is_429_and_recorded_refused(app):
    plaintext, tok = await _token(app)
    other, _ = await _token(app, email="b@example.com")
    async with _client(app) as c:
        for _ in range(10):
            assert (await _call(c, plaintext, run_id="run-A")).status_code == 200
        r = await _call(c, plaintext, run_id="run-A")
        assert r.status_code == 429
        assert r.json() == {"ok": False, "error": RUN_SENTENCE, "cost_usd": 0, "latency_ms": 0}
        assert (await _call(c, plaintext, run_id="run-A")).status_code == 429
        # Another run of the same token, and the same run id on another owner's token, are fresh.
        assert (await _call(c, plaintext, run_id="run-B")).status_code == 200
        assert (await _call(c, other, run_id="run-A")).status_code == 200
    events = await _events(app, token_id=tok.id, run_id="run-A")
    assert [e.status for e in events] == ["ok"] * 10 + ["refused"] * 2
    assert all(e.cost_usd == 0 for e in events if e.status == "refused")


async def test_5_same_run_id_on_another_token_of_the_same_owner_is_its_own_run(app):
    a, tok = await _token(app)
    b, _ = await _token(app)
    await _seed_tool_events(app, tok, 10, run_id="r")
    async with _client(app) as c:
        assert (await _call(c, a, run_id="r")).status_code == 429
        assert (await _call(c, b, run_id="r")).status_code == 200


async def test_review_focus_4_no_run_id_each_call_its_own_run_but_121st_in_a_minute_429(app):
    """A token reused across runs (no run id header) can't dodge the per-minute limit."""
    plaintext, tok = await _token(app, "agent", tools=["calculator"], agent_id="agt_rf4")
    async with _client(app) as c:
        for i in range(120):  # far past 10: without a run id each call is its own run
            r = await _call(c, plaintext)
            assert r.status_code == 200, (i, r.text)
        r = await _call(c, plaintext)
        assert r.status_code == 429
        assert r.json()["error"] == MINUTE_SENTENCE
        # A fresh run id doesn't help either: the limit is per agent, not per run.
        r = await _call(c, plaintext, run_id="fresh")
        assert r.status_code == 429 and r.json()["error"] == MINUTE_SENTENCE
    statuses = [e.status for e in await _events(app, token_id=tok.id)]
    assert statuses == ["ok"] * 120 + ["refused"] * 2
    assert all(e.run_id is None for e in (await _events(app))[:120])


async def test_6_minute_limit_is_per_agent_across_its_tokens(app):
    _, old = await _token(app, "agent", tools=["calculator"], agent_id="agt_m")
    new, _ = await _token(app, "agent", tools=["calculator"], agent_id="agt_m")
    elsewhere, _ = await _token(app, "agent", tools=["calculator"], agent_id="agt_other")
    await _seed_tool_events(app, old, 120)
    async with _client(app) as c:
        r = await _call(c, new)
        assert r.status_code == 429 and r.json()["error"] == MINUTE_SENTENCE
        assert (await _call(c, elsewhere)).status_code == 200


async def test_6_minute_window_and_refusals_do_not_count(app):
    plaintext, tok = await _token(app, "agent", tools=["calculator"], agent_id="agt_w")
    await _seed_tool_events(app, tok, 119)
    await _seed_tool_events(app, tok, 50, status="refused")
    async with app.state.sessionmaker() as s:
        s.add(
            ToolEvent(
                owner_id=tok.owner_id,
                agent_id=tok.agent_id,
                token_id=tok.id,
                tool="calculator",
                status="ok",
                cost_usd=Decimal(0),
                latency_ms=1,
                created_at=datetime.now(UTC) - timedelta(seconds=61),
            )
        )
        await s.commit()
    async with _client(app) as c:
        assert (await _call(c, plaintext)).status_code == 200  # the 120th
        assert (await _call(c, plaintext)).status_code == 429


async def test_6_dev_tokens_are_limited_per_token(app):
    plaintext, tok = await _token(app)
    other, _ = await _token(app)
    await _seed_tool_events(app, tok, 120)
    async with _client(app) as c:
        r = await _call(c, plaintext)
        assert r.status_code == 429 and r.json()["error"] == MINUTE_SENTENCE
        assert (await _call(c, other)).status_code == 200


async def test_7_cap_reached_by_model_spend_alone_refuses_tools(app):
    plaintext, tok = await _token(app, cap=Decimal("1.00"))
    await _seed_model_spend(app, tok, "1.00")
    async with _client(app) as c:
        r = await _call(c, plaintext)
    assert r.status_code == 429
    assert r.json()["error"].startswith(CAP_SENTENCE.format(1))
    assert r.json()["code"] == "daily_limit"
    [ev] = await _events(app)
    assert (ev.status, ev.cost_usd) == ("refused", Decimal(0))


async def test_tool_gateway_refuses_agent_over_share(app):
    plaintext, tok = await _token(
        app, "agent", tools=["calculator"], agent_id="agt_1", cap=Decimal("1.00")
    )
    await _seed_model_spend(app, tok, "0.60")
    async with _client(app) as c:
        r = await _call(c, plaintext)
    assert r.status_code == 429
    assert r.json()["error"].startswith(
        "Deployed agents have used their share of today's limit ($0.60). It renews at 00:00 UTC on "
    )
    assert r.json()["code"] == "agent_share_limit"
    [ev] = await _events(app)
    assert (ev.status, ev.cost_usd) == ("refused", Decimal(0))


async def test_7_tool_spend_counts_toward_the_cap_for_tools_and_models(app):
    _with_tavily(app)
    plaintext, tok = await _token(app, cap=Decimal("0.01"))
    await _seed_model_spend(app, tok, "0.005")
    async with _client(app) as c:
        r = await _call(c, plaintext, "web_search", {"query": "zerolag"})
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["provider"] == "tavily" and j["cost_usd"] == 0.008
        # 0.005 model + 0.008 tool >= 0.01: both gateways now refuse.
        r = await _call(c, plaintext)
        assert r.status_code == 429 and r.json()["error"].startswith(CAP_SENTENCE.format(0.01))
        r = await c.post("/gateway/v1/messages", json=_body(), headers=_auth(plaintext))
        assert r.status_code == 429
        assert r.json()["error"]["message"].startswith(CAP_SENTENCE.format(0.01))
    async with app.state.sessionmaker() as s:
        assert await spent_today(s, tok.owner_id, datetime.now(UTC)) == Decimal("0.013000")
    paid = [e for e in await _events(app) if e.status == "ok"]
    assert [(e.tool, e.provider, e.cost_usd) for e in paid] == [
        ("web_search", "tavily", Decimal("0.008000"))
    ]


async def test_check_order_5_before_6_before_7(app):
    plaintext, tok = await _token(app, "agent", tools=["calculator"], agent_id="agt_o", cap=1)
    await _seed_model_spend(app, tok, "5")  # cap reached
    await _seed_tool_events(app, tok, 120, run_id="r")  # minute and run both reached
    async with _client(app) as c:
        assert (await _call(c, plaintext, run_id="r")).json()["error"] == RUN_SENTENCE
        assert (await _call(c, plaintext, run_id="s")).json()["error"] == MINUTE_SENTENCE
    async with app.state.sessionmaker() as s:
        await s.execute(ToolEvent.__table__.delete())
        await s.commit()
    async with _client(app) as c:
        r = await _call(c, plaintext, run_id="r")
        assert r.status_code == 429 and r.json()["error"].startswith(CAP_SENTENCE.format(1))


async def test_check_order_4_before_5(app):
    plaintext, tok = await _token(app)
    await _seed_tool_events(app, tok, 10, run_id="r")
    async with _client(app) as c:
        r = await _call(c, plaintext, body={"bad": 1}, run_id="r")
    assert r.status_code == 422


# --- recording ------------------------------------------------------------------------


async def test_event_is_committed_before_the_response(app):
    plaintext, _ = await _token(app)
    wrapped = ProbeOnResponse(app)

    async def probe(body: bytes) -> int:
        async with app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(ToolEvent))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapped), base_url="http://test"
    ) as c:
        wrapped.arm("POST", "/tools/calculator", probe)
        assert (await _call(c, plaintext)).status_code == 200
        assert wrapped.result == 1
        wrapped.arm("POST", "/tools/calculator", probe)
        assert (await _call(c, plaintext, run_id="r")).status_code == 200
        assert wrapped.result == 2


async def test_refusal_is_committed_before_the_response(app):
    plaintext, tok = await _token(app, cap=Decimal(1))
    await _seed_model_spend(app, tok, "1")
    wrapped = ProbeOnResponse(app)

    async def probe(body: bytes) -> list[str]:
        async with app.state.sessionmaker() as s:
            return list((await s.scalars(select(ToolEvent.status))).all())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wrapped), base_url="http://test"
    ) as c:
        wrapped.arm("POST", "/tools/calculator", probe)
        assert (await _call(c, plaintext)).status_code == 429
    assert wrapped.result == ["refused"]


async def test_provider_keys_never_in_response_or_events(app, caplog):
    _with_tavily(app)
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        r = await _call(c, plaintext, "web_search", {"query": "zerolag"})
    assert r.status_code == 200 and r.json()["provider"] == "tavily"
    assert TAVILY_KEY not in r.text
    assert "test-upstream-key" not in r.text and "test-openai-key" not in r.text
    for ev in await _events(app):
        assert TAVILY_KEY not in repr(vars(ev))
    assert TAVILY_KEY not in caplog.text


async def test_agent_id_and_provider_recorded(app):
    def handler(request):
        return httpx.Response(
            200, json={"results": [{"title": "S", "url": "https://s.example/", "content": "c"}]}
        )

    app.state.tools_http = lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), **kw
    )
    plaintext, _ = await _token(app, "agent", tools=["web_search"], agent_id="agt_p")
    async with _client(app) as c:
        r = await _call(c, plaintext, "web_search", {"query": "q"})
    assert r.json()["provider"] == "searxng" and r.json()["cost_usd"] == 0
    [ev] = await _events(app)
    assert (ev.agent_id, ev.provider, ev.status) == ("agt_p", "searxng", "ok")


# --- isolation ------------------------------------------------------------------------


async def test_another_owners_spend_and_calls_do_not_count(app):
    mine, my_tok = await _token(app, "agent", tools=["calculator"], agent_id="agt_x", cap=1)
    theirs, their_tok = await _token(
        app, "agent", email="b@example.com", tools=["calculator"], agent_id="agt_y", cap=1
    )
    await _seed_model_spend(app, their_tok, "50")
    await _seed_tool_events(app, their_tok, 120, run_id="shared", cost="1")
    async with _client(app) as c:
        assert (await _call(c, theirs, run_id="shared")).status_code == 429
        r = await _call(c, mine, run_id="shared")
    assert r.status_code == 200 and r.json()["ok"] is True
    async with app.state.sessionmaker() as s:
        assert await spent_today(s, my_tok.owner_id, datetime.now(UTC)) == Decimal(0)


def test_registry_module_is_the_one_routes_use():
    assert tool_routes.REGISTRY is registry.REGISTRY


# --- fix round 1: concurrency, body size, cancellation, shared agent ids ----------------


def _sleepy(monkeypatch, seconds=0.2, started=None):
    async def sleepy(data, ctx):
        if started is not None:
            started.set()
        await asyncio.sleep(seconds)
        return ToolResult(ok=True, result={"slept": True}, provider="fake")

    calc = REGISTRY["calculator"]
    monkeypatch.setitem(
        REGISTRY, "calculator", ToolDef("calculator", "x", calc.input_schema, sleepy)
    )


async def test_concurrent_calls_cannot_bypass_the_run_limit(app, monkeypatch):
    _sleepy(monkeypatch)
    plaintext, tok = await _token(app)
    async with _client(app) as c:
        rs = await asyncio.gather(*(_call(c, plaintext, run_id="race") for _ in range(15)))
    codes = sorted(r.status_code for r in rs)
    assert codes == [200] * 10 + [429] * 5
    assert all(r.json()["error"] == RUN_SENTENCE for r in rs if r.status_code == 429)
    events = await _events(app, token_id=tok.id, run_id="race")
    assert sorted(e.status for e in events) == ["ok"] * 10 + ["refused"] * 5
    # Every call that ran has its final values, not the placeholder's.
    assert all(e.provider == "fake" and e.latency_ms > 0 for e in events if e.status == "ok")


async def test_concurrent_calls_cannot_bypass_the_minute_limit_across_an_agents_tokens(
    app, monkeypatch
):
    _sleepy(monkeypatch)
    made = [
        await _token(app, "agent", tools=["calculator"], agent_id="agt_race") for _ in range(16)
    ]
    await _seed_tool_events(app, made[0][1], 110)
    async with _client(app) as c:
        # Each call on its own token: the token row locks can't serialise them.
        rs = await asyncio.gather(*(_call(c, plaintext) for plaintext, _ in made))
    codes = sorted(r.status_code for r in rs)
    assert codes == [200] * 10 + [429] * 6
    assert all(r.json()["error"] == MINUTE_SENTENCE for r in rs if r.status_code == 429)


async def test_a_cancelled_call_still_records_its_event(app, monkeypatch):
    started = asyncio.Event()
    _sleepy(monkeypatch, 0.3, started)
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        task = asyncio.ensure_future(_call(c, plaintext, run_id="gone"))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    for _ in range(50):  # the shielded tool finishes and records after the cancel
        [ev] = await _events(app)
        if ev.provider == "fake":
            break
        await asyncio.sleep(0.05)
    assert (ev.status, ev.provider, ev.run_id) == ("ok", "fake", "gone")
    assert ev.latency_ms >= 300


async def test_a_failed_final_record_still_leaves_the_call_counted(app, monkeypatch):
    plaintext, tok = await _token(app)

    def broken():
        raise RuntimeError("db down")

    async with _client(app) as c:
        monkeypatch.setattr(tool_routes, "_finish_sessionmaker", lambda request: broken())
        assert (await _call(c, plaintext, run_id="r")).status_code == 200
    [ev] = await _events(app, token_id=tok.id)
    assert (ev.status, ev.run_id) == ("ok", "r")  # the placeholder counts toward the limits


async def test_request_body_is_capped_at_64_kb(app):
    plaintext, _ = await _token(app)
    big = b'{"expression": "' + b"1" * (64 * 1024) + b'"}'
    async with _client(app) as c:
        r = await c.post(
            "/tools/calculator",
            content=big,
            headers={**_auth(plaintext), "Content-Type": "application/json"},
        )
        assert r.status_code == 413
        assert r.json()["ok"] is False and r.json()["error"] == "That request is too large."

        async def chunks():  # no Content-Length: the streamed body is capped too
            for _ in range(80):
                yield b" " * 1024

        r = await c.post("/tools/calculator", content=chunks(), headers=_auth(plaintext))
        assert r.status_code == 413
        assert r.json()["error"] == "That request is too large."
        ok = b'{"expression": "1"}' + b" " * (60 * 1024)
        r = await c.post(
            "/tools/calculator",
            content=ok,
            headers={**_auth(plaintext), "Content-Type": "application/json"},
        )
        assert r.status_code == 200
    assert len(await _events(app)) == 1


async def test_404_sentence_truncates_the_name(app):
    plaintext, _ = await _token(app)
    async with _client(app) as c:
        r = await _call(c, plaintext, "x" * 300, {})
    assert r.status_code == 404
    assert r.json()["error"] == f"There's no tool called {'x' * 64}."


async def test_two_owners_sharing_an_agent_id_do_not_share_limits(app):
    mine, _ = await _token(app, "agent", tools=["calculator"], agent_id="agt_same")
    _, theirs = await _token(
        app, "agent", email="b@example.com", tools=["calculator"], agent_id="agt_same"
    )
    await _seed_tool_events(app, theirs, 120)
    async with _client(app) as c:
        r = await _call(c, mine)
    assert r.status_code == 200 and r.json()["ok"] is True


@pytest.mark.parametrize("payload", [{"x": float("nan")}, {"x": "\ud800"}, {"x": [float("inf")]}])
async def test_unserialisable_result_is_a_plain_error_recorded_as_error(app, monkeypatch, payload):
    plaintext, _ = await _token(app)

    async def odd(data, ctx):
        return ToolResult(ok=True, result=payload)

    tool = REGISTRY["fetch_json"]
    monkeypatch.setitem(REGISTRY, "fetch_json", ToolDef("fetch_json", "x", tool.input_schema, odd))
    async with _client(app) as c:
        r = await _call(c, plaintext, "fetch_json", {"url": "https://example.com"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False and j["error"] == "The tool's reply couldn't be read."
    assert "result" not in j
    [ev] = await _events(app)
    assert ev.status == "error"


async def test_web_search_with_a_lone_surrogate_title_answers_ok(app):
    plaintext, _ = await _token(app)

    def handler(request):
        raw = (
            '{"results": [{"title": "a\\ud800b", "url": "https://e.com/", "content": "s\\u2028"}]}'
        )
        return httpx.Response(200, content=raw.encode())

    app.state.tools_http = lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), **kw
    )
    async with _client(app) as c:
        r = await _call(c, plaintext, "web_search", {"query": "q"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["result"]["results"][0]["title"] == "ab"
    [ev] = await _events(app)
    assert ev.status == "ok"


async def test_run_cap_follows_token(app):
    async with app.state.sessionmaker() as s:
        user = User(email="cap@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        big, _ = await issue_token(s, user.id, "dev", "t", max_tool_calls=150)
        small, _ = await issue_token(s, user.id, "dev", "t")
        await s.commit()
    async with _client(app) as c:
        for _ in range(11):  # past the default 10
            assert (await _call(c, big, run_id="r")).status_code == 200
        for _ in range(10):
            assert (await _call(c, small, run_id="r")).status_code == 200
        r = await _call(c, small, run_id="r")
        assert r.status_code == 429 and r.json()["error"] == RUN_SENTENCE
    async with app.state.sessionmaker() as s:
        tok = await s.scalar(select(ModelToken).where(ModelToken.max_tool_calls == 150))
    await _seed_tool_events(app, tok, 139, run_id="r")  # 11 + 139 = 150
    async with _client(app) as c:
        r = await _call(c, big, run_id="r")
        assert r.status_code == 429
        assert r.json()["error"] == "This run has used its 150 tool calls."


async def test_task_tokens_get_higher_tool_minute_limit(app):
    async with app.state.sessionmaker() as s:
        user = User(email="lr@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        plaintext, tok = await issue_token(
            s, user.id, "agent", "t", "agt_lr", tools=["calculator"], long_running=True
        )
        await s.commit()
    await _seed_tool_events(app, tok, 599)
    async with _client(app) as c:
        assert (await _call(c, plaintext)).status_code == 200  # the 600th
        r = await _call(c, plaintext)
        assert r.status_code == 429 and r.json()["error"] == MINUTE_SENTENCE
