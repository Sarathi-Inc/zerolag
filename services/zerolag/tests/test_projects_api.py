import asyncio

import httpx
import pytest
from sqlalchemy import select
from test_builder_loop import (
    PW,
    QUESTION,
    SUMMARY,
    Script,
    _msg,
    _versions,
    prd_input,
    text,
    tool,
)

from zerolag.builder.models import Project
from zerolag.builder.prd import PrdView
from zerolag.generate import build as build_mod
from zerolag.runtime.models import AgentRuntime


@pytest.fixture(autouse=True)
def _no_build_run(monkeypatch):
    """Approve starts a background build; these tests cover the plan flow only (the build
    itself is tested in test_generate_build.py), so the build task does nothing."""

    async def idle(app, project_id, build_id, actor="owner", actor_user_id=None):
        build_mod._running.discard(project_id)

    monkeypatch.setattr(build_mod, "run_build", idle)


@pytest.fixture
async def c(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
        assert r.status_code == 201
        yield client


def _plan(**over):
    return _msg([tool("submit_prd", prd_input(**over))])


async def test_create_with_prompt_runs_first_turn(c, upstream_mock):
    Script(upstream_mock, _msg([text("Thanks!"), tool("ask_question", QUESTION)]))
    r = await c.post("/api/projects", json={"prompt": "An FAQ bot for my cafe"})
    assert r.status_code == 201
    d = r.json()
    assert d["id"].startswith("prj_")
    assert d["prompt"] == "An FAQ bot for my cafe"
    assert d["title"] == "An FAQ bot for my cafe"
    assert d["status"] == "conversing"
    assert d["prd"] is None
    assert "transcript" not in d
    assert [m["role"] for m in d["messages"]] == ["user", "assistant", "assistant"]
    assert d["messages"][2]["question"]["options"][0] == {"id": "a", "label": "Customers"}
    assert d["createdAt"].endswith(("Z", "+00:00"))
    assert d["updatedAt"]


async def test_create_without_prompt_is_empty(c, upstream_mock):
    s = Script(upstream_mock)
    r = await c.post("/api/projects", json={})
    assert r.status_code == 201
    d = r.json()
    assert d["messages"] == [] and d["prd"] is None and d["status"] == "conversing"
    assert s.bodies == []


async def test_long_prompt_title(c, upstream_mock):
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    prompt = "x" * 80
    d = (await c.post("/api/projects", json={"prompt": prompt})).json()
    assert d["title"] == "x" * 57 + "..."
    assert d["prompt"] == prompt


async def test_plan_flow_list_get_message_title(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    assert d["status"] == "prd"
    assert d["title"] == "FAQ bot"
    prd = d["prd"]
    assert prd["version"] == 1 and prd["changed"] == []
    assert prd["outOfScope"] == ["Refunds"]
    assert prd["modelTier"]["tier"] == "small"
    PrdView.model_validate(prd)

    Script(upstream_mock, _plan(name="Cafe FAQ bot", tone="Formal"))
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "Make it formal"})
    assert r.status_code == 200
    d2 = r.json()
    assert d2["prd"]["version"] == 2
    assert set(d2["prd"]["changed"]) == {"name", "tone"}
    assert d2["title"] == "Cafe FAQ bot"

    assert (await c.get(f"/api/projects/{d['id']}")).json() == d2

    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    other = (await c.post("/api/projects", json={"prompt": "Second"})).json()
    listed = (await c.get("/api/projects")).json()
    assert [p["id"] for p in listed] == [other["id"], d["id"]]
    assert set(listed[0]) == {
        "id",
        "title",
        "status",
        "updatedAt",
        "messageCount",
        "deployment",
        "runs_week",
        "needs_you",
    }
    # a planned project carries its job line (the Agents list's second line)
    assert listed[1]["job"]
    assert listed[0]["deployment"] == "none"
    assert listed[1]["title"] == "Cafe FAQ bot"


async def test_approve_latest(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    r = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert r.status_code == 200
    assert r.json()["status"] == "building"
    assert r.json()["prd"]["version"] == 1
    assert r.json()["build"]["status"] == "building"
    assert (await c.get("/api/projects")).json()[0]["status"] == "building"


async def test_approve_without_body(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    url = f"/api/projects/{d['id']}/approve"
    r = await c.post(url, headers={"Content-Type": "application/json"})
    assert r.status_code == 200


async def test_approve_with_tier_override_makes_new_version(c, app, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    assert d["prd"]["modelTier"]["tier"] == "small"
    r = await c.post(f"/api/projects/{d['id']}/approve", json={"modelTier": "standard"})
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "building"
    assert out["prd"]["version"] == 2
    assert out["prd"]["changed"] == ["modelTier"]
    assert out["prd"]["modelTier"]["tier"] == "standard"
    v1, v2 = await _versions(app, d["id"])
    assert v1.approved_at is None and v2.approved_at is not None


async def test_approve_same_tier_override_keeps_version(c, app, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    r = await c.post(f"/api/projects/{d['id']}/approve", json={"modelTier": "small"})
    assert r.json()["prd"]["version"] == 1
    assert len(await _versions(app, d["id"])) == 1


async def test_approve_rejects_large_tier(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    r = await c.post(f"/api/projects/{d['id']}/approve", json={"modelTier": "large"})
    assert r.status_code == 422


async def test_approve_twice_second_is_409(c, app, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    first = await c.post(f"/api/projects/{d['id']}/approve", json={})
    second = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json() == {"detail": "Zerolag is already building this agent."}
    vs = await _versions(app, d["id"])
    assert len([v for v in vs if v.approved_at]) == 1


async def test_concurrent_approve_exactly_one_wins(c, app, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    url = f"/api/projects/{d['id']}/approve"
    rs = await asyncio.gather(
        c.post(url, json={"modelTier": "standard"}),
        c.post(url, json={"modelTier": "standard"}),
        c.post(url, json={}),
    )
    assert sorted(r.status_code for r in rs) == [200, 409, 409]
    vs = await _versions(app, d["id"])
    assert len([v for v in vs if v.approved_at]) == 1
    assert len(vs) <= 2


async def test_approve_before_plan_is_409(c, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    r = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "There's no plan to approve yet."}


async def test_message_after_approve_is_409(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    await c.post(f"/api/projects/{d['id']}/approve", json={})
    s = Script(upstream_mock)
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "change it"})
    assert r.status_code == 409
    assert r.json() == {"detail": "This plan is approved. Start a new agent to make changes."}
    assert s.bodies == []


async def test_message_while_busy_is_409(c, upstream_mock):
    gate = asyncio.Event()
    calls = []

    async def slow(request):
        calls.append(request)
        await gate.wait()
        return httpx.Response(200, json=_msg([tool("show_summary", SUMMARY)]))

    Script(upstream_mock, _msg([text("hi")], "end_turn"))
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    upstream_mock.client._transport = httpx.MockTransport(slow)
    url = f"/api/projects/{d['id']}/messages"
    first = asyncio.create_task(c.post(url, json={"text": "one"}))
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    r = await c.post(url, json={"text": "two"})
    assert r.status_code == 409
    assert r.json() == {"detail": "The builder is still working on your last message."}
    gate.set()
    await first


async def test_empty_message_rejected(c, upstream_mock):
    Script(upstream_mock, _msg([text("hi")], "end_turn"))
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "  "})
    assert r.status_code == 422


async def test_list_counts_messages(c, upstream_mock):
    Script(upstream_mock, _msg([text("hi")], "end_turn"))
    empty = (await c.post("/api/projects", json={})).json()
    talked = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    counts = {p["id"]: p["messageCount"] for p in (await c.get("/api/projects")).json()}
    assert counts == {empty["id"]: 0, talked["id"]: len(talked["messages"])}
    assert counts[talked["id"]] == 2


async def test_list_only_own_projects(app, c, upstream_mock):
    Script(upstream_mock, _msg([text("hi")], "end_turn"))
    await c.post("/api/projects", json={"prompt": "mine"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as b:
        await b.post("/api/auth/signup", json={"email": "b@example.com", "password": PW})
        assert (await b.get("/api/projects")).json() == []
    async with app.state.sessionmaker() as s:
        assert len((await s.scalars(select(Project))).all()) == 1


async def test_approve_while_turn_running_is_409_then_succeeds(c, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    gate = asyncio.Event()
    calls = []

    async def slow(request):
        calls.append(request)
        await gate.wait()
        return httpx.Response(200, json=_plan(name="Renamed"))

    upstream_mock.client._transport = httpx.MockTransport(slow)
    first = asyncio.create_task(
        c.post(f"/api/projects/{d['id']}/messages", json={"text": "rename it"})
    )
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    r = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert r.status_code == 409
    assert r.json() == {"detail": "The builder is still working on your last message."}
    gate.set()
    assert (await first).json()["prd"]["version"] == 2
    ok = await c.post(f"/api/projects/{d['id']}/approve", json={})
    assert ok.status_code == 200 and ok.json()["prd"]["version"] == 2


async def test_busy_message_does_not_set_prompt(c, upstream_mock):
    d = (await c.post("/api/projects", json={})).json()
    s = Script(upstream_mock, _msg([text("hi")], "end_turn"))
    r = await c.post(f"/api/projects/{d['id']}/messages", json={"text": "An FAQ bot"})
    assert r.json()["prompt"] == "An FAQ bot" and r.json()["title"] == "An FAQ bot"
    assert len(s.bodies) == 1


async def test_approve_override_without_routable_model_is_409(c, app, upstream_mock):
    Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    saved = app.state.provider_keys
    app.state.provider_keys = {}
    try:
        r = await c.post(f"/api/projects/{d['id']}/approve", json={"modelTier": "standard"})
    finally:
        app.state.provider_keys = saved
    assert r.status_code == 409
    assert r.json() == {"detail": "That model size isn't available right now."}
    assert (await c.get(f"/api/projects/{d['id']}")).json()["status"] == "prd"


async def test_project_writes_require_json(c, upstream_mock):
    s = Script(upstream_mock, _plan())
    d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
    calls = len(s.bodies)
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    for url, body in (
        ("/api/projects", b"prompt=x"),
        (f"/api/projects/{d['id']}/messages", b"text=x"),
        (f"/api/projects/{d['id']}/approve", b""),
    ):
        r = await c.post(url, content=body, headers=form)
        assert r.status_code == 415, url
    assert len(s.bodies) == calls
    listed = (await c.get("/api/projects")).json()
    assert len(listed) == 1 and listed[0]["status"] == "prd"


async def test_project_writes_check_login_before_content_type(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as anon:
        for url in ("/api/projects", "/api/projects/x/messages", "/api/projects/x/approve"):
            assert (await anon.post(url)).status_code == 401, url


async def test_first_message_sets_prompt_and_title_with_the_message(c, upstream_mock):
    """The prompt and title are committed with the person's first message, not after the
    reply, so a reload during a long turn already shows them."""
    d = (await c.post("/api/projects", json={})).json()
    gate = asyncio.Event()
    calls = []

    async def slow(request):
        calls.append(request)
        await gate.wait()
        return httpx.Response(200, json=_msg([text("hi")], "end_turn"))

    upstream_mock.client._transport = httpx.MockTransport(slow)
    url = f"/api/projects/{d['id']}/messages"
    first = asyncio.create_task(c.post(url, json={"text": "A cafe FAQ bot"}))
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    try:
        mid = (await c.get(f"/api/projects/{d['id']}")).json()
        assert [m["role"] for m in mid["messages"]] == ["user"]
        assert mid["prompt"] == "A cafe FAQ bot"
        assert mid["title"] == "A cafe FAQ bot"
        listed = (await c.get("/api/projects")).json()
        assert listed[0]["title"] == "A cafe FAQ bot"
    finally:
        gate.set()
        r = await first
    assert r.json()["prompt"] == "A cafe FAQ bot" and r.json()["title"] == "A cafe FAQ bot"


async def test_list_shows_each_projects_deployment(app, c, upstream_mock):
    """The Agents list marks a running deployment "Live" from this field."""
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    live = (await c.post("/api/projects", json={"prompt": "Live one"})).json()
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    idle = (await c.post("/api/projects", json={"prompt": "Idle one"})).json()
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, live["id"])
        s.add(
            AgentRuntime(
                project_id=project.id,
                owner_id=project.owner_id,
                slug="live-one",
                deployed_status="running",
            )
        )
        await s.commit()
    listed = {p["id"]: p["deployment"] for p in (await c.get("/api/projects")).json()}
    assert listed == {live["id"]: "running", idle["id"]: "none"}
