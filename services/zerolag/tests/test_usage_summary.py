from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import issue_token
from zerolag.runtime.models import AgentRuntime

PW = "correct horse battery"
HAIKU = "anthropic/claude-haiku-5-5"


async def _signup(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    async with app.state.sessionmaker() as s:
        uid = await s.scalar(select(User.id).where(User.email == email))
    return c, uid


async def _project(app, owner: str, title: str) -> tuple[str, str]:
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=owner, title=title, prompt="x", status="ready")
        s.add(p)
        await s.flush()
        rt = AgentRuntime(project_id=p.id, owner_id=owner)
        s.add(rt)
        await s.commit()
        return p.id, rt.id


async def _event(app, owner, purpose, cost, *, agent_id=None, model=HAIKU, days_ago=0, out=10):
    async with app.state.sessionmaker() as s:
        _, tok = await issue_token(s, owner, purpose, "t", agent_id=agent_id)
        s.add(
            UsageEvent(
                owner_id=owner,
                agent_id=agent_id,
                token_id=tok.id,
                model_id=model,
                input_tokens=5,
                output_tokens=out,
                cost_usd=Decimal(cost),
                status_code=200,
                latency_ms=1,
                streamed=False,
                created_at=datetime.now(UTC) - timedelta(days=days_ago),
            )
        )
        await s.commit()


async def test_empty_usage_is_zero_filled(app):
    c, _ = await _signup(app, "a@example.com")
    r = await c.get("/api/usage?days=7")
    assert r.status_code == 200
    j = r.json()
    assert len(j["daily"]) == 7
    assert all(d["costUsd"] == 0 and d["calls"] == 0 for d in j["daily"])
    assert j["daily"][-1]["date"] == datetime.now(UTC).strftime("%Y-%m-%d")
    assert j["byModel"] == [] and j["bySource"] == [] and j["byAgent"] == []
    assert j["totals"] == {"costUsd": 0, "calls": 0}
    assert j["today"]["spentUsd"] == 0
    assert j["today"]["capUsd"] == 20
    assert j["today"]["resetsAt"].endswith("T00:00:00Z")


async def test_days_validated(app):
    c, _ = await _signup(app, "a@example.com")
    for bad in ("0", "91", "x"):
        assert (await c.get(f"/api/usage?days={bad}")).status_code == 422
    assert (await c.get("/api/usage?days=90")).status_code == 200
    assert len((await c.get("/api/usage")).json()["daily"]) == 30


async def test_attribution_by_source_agent_model_and_day(app):
    c, uid = await _signup(app, "a@example.com")
    p1, r1 = await _project(app, uid, "Refund bot")
    p2, r2 = await _project(app, uid, "FAQ bot")
    await _event(app, uid, "builder", "0.10")
    await _event(app, uid, "preview", "0.02", agent_id=r1)
    await _event(app, uid, "agent", "0.03", agent_id=r1, days_ago=1)
    await _event(
        app, uid, "agent", "0.05", agent_id=r2, model="anthropic/claude-sonnet-5-5", days_ago=2
    )
    await _event(app, uid, "dev", "0.01")
    await _event(app, uid, "agent", "9", agent_id=r1, days_ago=40)  # outside a 30-day window

    j = (await c.get("/api/usage?days=30")).json()
    assert j["totals"] == {"costUsd": 0.21, "calls": 5}
    assert len(j["daily"]) == 30
    by_date = {d["date"]: d for d in j["daily"]}
    today = datetime.now(UTC).date()
    assert by_date[today.isoformat()]["costUsd"] == 0.13
    assert by_date[today.isoformat()]["calls"] == 3
    assert by_date[(today - timedelta(days=1)).isoformat()]["costUsd"] == 0.03
    assert j["today"]["spentUsd"] == 0.13

    src = {s["source"]: s for s in j["bySource"]}
    assert set(src) == {"builder", "test", "deployed", "api"}
    assert src["builder"]["costUsd"] == 0.1
    assert src["test"]["costUsd"] == 0.02
    assert src["deployed"]["costUsd"] == 0.08 and src["deployed"]["calls"] == 2
    assert src["api"]["costUsd"] == 0.01

    agents = {a["name"]: a for a in j["byAgent"]}
    assert agents["Refund bot"]["projectId"] == p1
    assert agents["Refund bot"]["costUsd"] == 0.05 and agents["Refund bot"]["calls"] == 2
    assert agents["FAQ bot"]["projectId"] == p2 and agents["FAQ bot"]["costUsd"] == 0.05
    assert agents["Building agents"]["projectId"] is None
    assert agents["Building agents"]["costUsd"] == 0.1
    # sorted by cost, biggest first
    costs = [a["costUsd"] for a in j["byAgent"]]
    assert costs == sorted(costs, reverse=True)

    models = {m["modelId"]: m for m in j["byModel"]}
    assert models["anthropic/claude-sonnet-5-5"]["costUsd"] == 0.05
    assert models["anthropic/claude-sonnet-5-5"]["label"] != "anthropic/claude-sonnet-5-5"
    assert models[HAIKU]["calls"] == 4
    assert models[HAIKU]["inputTokens"] == 20 and models[HAIKU]["outputTokens"] == 40


async def test_judge_improver_and_unknown_purposes_are_grouped(app):
    """Judging, improving and memory upkeep each land in a source; none of them crashes."""
    c, uid = await _signup(app, "a@example.com")
    pid, _rt = await _project(app, uid, "News brief")
    await _event(app, uid, "judge", "0.01", agent_id=pid)
    await _event(app, uid, "improver", "0.04", agent_id=pid)
    await _event(app, uid, "memory", "0.02")
    r = await c.get("/api/usage?days=7")
    assert r.status_code == 200
    src = {s["source"]: s["costUsd"] for s in r.json()["bySource"]}
    assert src == {"test": 0.01, "builder": 0.04, "other": 0.02}
    agents = {a["name"]: a["costUsd"] for a in r.json()["byAgent"]}
    assert agents["News brief"] == 0.05


async def test_today_has_agent_share(app):
    c, uid = await _signup(app, "a@example.com")
    _, rt = await _project(app, uid, "Refund bot")
    await _event(app, uid, "agent", "1.25", agent_id=rt)
    await _event(app, uid, "builder", "0.50")
    today = (await c.get("/api/usage")).json()["today"]
    assert today["agentSpentUsd"] == 1.25
    assert today["agentCapUsd"] == 12.0
    assert today["spentUsd"] == 1.75


async def test_project_usage_is_limited_to_that_project(app):
    c, uid = await _signup(app, "a@example.com")
    p1, r1 = await _project(app, uid, "Refund bot")
    _, r2 = await _project(app, uid, "FAQ bot")
    await _event(app, uid, "builder", "0.10")
    await _event(app, uid, "preview", "0.02", agent_id=r1)
    await _event(app, uid, "agent", "0.05", agent_id=r2)
    j = (await c.get(f"/api/projects/{p1}/usage?days=7")).json()
    assert len(j["daily"]) == 7
    assert j["totals"] == {"costUsd": 0.02, "calls": 1}
    assert j["today"]["spentUsd"] == 0.02  # the project's spend ...
    assert j["today"]["accountSpentUsd"] == 0.17  # ... beside the account's
    assert j["today"]["capUsd"] == 20
    assert [a["name"] for a in j["byAgent"]] == ["Refund bot"]
    assert [s["source"] for s in j["bySource"]] == ["test"]
    assert (await c.get(f"/api/projects/{p1}/usage?days=0")).status_code == 422


async def test_other_users_project_usage_is_404_and_data_not_mixed(app):
    a, uid_a = await _signup(app, "a@example.com")
    b, _ = await _signup(app, "b@example.com")
    pa, ra = await _project(app, uid_a, "Mine")
    await _event(app, uid_a, "agent", "0.5", agent_id=ra)
    assert (await b.get(f"/api/projects/{pa}/usage")).status_code == 404
    assert (await b.get("/api/usage")).json()["totals"] == {"costUsd": 0, "calls": 0}
    assert (await a.get("/api/usage")).json()["totals"]["calls"] == 1


async def _tool_event(app, owner, purpose, cost, *, tool="web_search", agent_id=None, status="ok"):
    from zerolag.tools.models import ToolEvent

    async with app.state.sessionmaker() as s:
        _, tok = await issue_token(s, owner, purpose, "t", agent_id=agent_id)
        s.add(
            ToolEvent(
                owner_id=owner,
                agent_id=agent_id,
                token_id=tok.id,
                tool=tool,
                provider="tavily" if Decimal(cost) else None,
                status=status,
                cost_usd=Decimal(cost),
                latency_ms=1,
            )
        )
        await s.commit()


async def test_tools_source_and_by_tool(app):
    c, uid = await _signup(app, "a@example.com")
    p1, r1 = await _project(app, uid, "Refund bot")
    await _event(app, uid, "agent", "0.03", agent_id=r1)
    await _tool_event(app, uid, "agent", "0.008", agent_id=r1)
    await _tool_event(app, uid, "agent", "0", tool="calculator", agent_id=r1)
    await _tool_event(app, uid, "dev", "0.008")
    await _tool_event(app, uid, "agent", "0", agent_id=r1, status="refused")

    j = (await c.get("/api/usage?days=7")).json()
    src = {s["source"]: s for s in j["bySource"]}
    # refusals aren't calls
    assert src["tools"] == {"source": "tools", "costUsd": 0.016, "calls": 3}
    assert src["deployed"] == {"source": "deployed", "costUsd": 0.03, "calls": 1}
    assert j["byTool"] == [
        {"tool": "web_search", "calls": 2, "costUsd": 0.016},
        {"tool": "calculator", "calls": 1, "costUsd": 0},
    ]
    agents = {a["name"]: a for a in j["byAgent"]}
    assert agents["Refund bot"]["costUsd"] == 0.038 and agents["Refund bot"]["calls"] == 3
    assert agents["Other API use"]["costUsd"] == 0.008
    assert j["totals"] == {"costUsd": 0.046, "calls": 4}
    assert j["daily"][-1]["costUsd"] == 0.046
    assert j["today"]["spentUsd"] == 0.046
    assert [m["modelId"] for m in j["byModel"]] == [HAIKU]  # tools aren't models

    proj = (await c.get(f"/api/projects/{p1}/usage?days=7")).json()
    assert proj["totals"] == {"costUsd": 0.038, "calls": 3}
    assert proj["today"]["spentUsd"] == 0.038 and proj["today"]["accountSpentUsd"] == 0.046
    assert [t["tool"] for t in proj["byTool"]] == ["web_search", "calculator"]
    assert proj["byTool"][0]["costUsd"] == 0.008

    empty, _ = await _signup(app, "e@example.com")
    assert (await empty.get("/api/usage")).json()["byTool"] == []


async def test_employee_spend_is_its_own_agent_row(app):
    """Final review I2: an AI employee has no runtime; its events carry its project id."""
    c, uid = await _signup(app, "a@example.com")
    async with app.state.sessionmaker() as s:
        employee = Project(owner_id=uid, title="Inbox helper", prompt="x", status="ready")
        assistant = Project(owner_id=uid, title="Assistant", prompt="x", kind="assistant")
        s.add_all([employee, assistant])
        await s.commit()
        eid, aid = employee.id, assistant.id
    await _event(app, uid, "employee", "0.04", agent_id=eid)
    await _tool_event(app, uid, "employee", "0.01", agent_id=eid)
    await _event(app, uid, "assistant", "0.02", agent_id=aid)
    await _event(app, uid, "dev", "0.05")

    j = (await c.get("/api/usage?days=7")).json()
    agents = {a["name"]: a for a in j["byAgent"]}
    assert agents["Inbox helper"] == {
        "projectId": eid,
        "name": "Inbox helper",
        "costUsd": 0.05,
        "calls": 2,
    }
    # the Assistant's own spend stays where it was, beside the API token's
    assert agents["Other API use"] == {
        "projectId": None,
        "name": "Other API use",
        "costUsd": 0.07,
        "calls": 2,
    }
    proj = (await c.get(f"/api/projects/{eid}/usage?days=7")).json()
    assert proj["totals"] == {"costUsd": 0.05, "calls": 2}


async def test_days_follow_the_users_time_zone(app):
    from zoneinfo import ZoneInfo

    c, uid = await _signup(app, "a@example.com")
    async with app.state.sessionmaker() as s:
        (await s.get(User, uid)).timezone = "Pacific/Kiritimati"  # UTC+14
        await s.commit()
    await _event(app, uid, "builder", "0.5")
    z = ZoneInfo("Pacific/Kiritimati")
    local_today = datetime.now(z).date()
    j = (await c.get("/api/usage?days=7")).json()
    assert j["daily"][-1] == {"date": local_today.isoformat(), "costUsd": 0.5, "calls": 1}
    assert j["today"]["spentUsd"] == 0.5
    next_midnight = datetime.combine(local_today + timedelta(days=1), datetime.min.time(), z)
    assert j["today"]["resetsAt"] == next_midnight.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    t = (await c.get("/api/usage/today")).json()
    assert t["resets_at"] == j["today"]["resetsAt"]
    await c.aclose()
