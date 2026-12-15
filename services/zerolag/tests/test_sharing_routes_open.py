"""Collaborators can build, test and read activity on an agent shared with them; strangers
still get 404, and every cost lands on the owner."""

import pytest
from sqlalchemy import select
from test_builder_loop import QUESTION, Script, _msg, tool
from test_generate_build import _login
from test_runtime_preview import Upstream as PreviewUpstream
from test_runtime_preview import _ready_project, _tokens, agents  # noqa: F401  (fixture)
from test_sharing_routes import _join

from zerolag.proxy.metering import UsageEvent

# Every route opened to collaborators: (method, path under /api/projects/{pid}, json body).
# The project is "conversing" with a finished build, so each write is a deterministic 409
# (no plan, not rebuildable, not ready, no test session) and each read answers.
ROUTES = [
    # builder
    ("GET", "", None),
    ("GET", "/usage", None),
    ("GET", "/versions", None),
    ("POST", "/messages", {"text": "hello"}),
    ("POST", "/approve", {}),
    # generate
    ("GET", "/build", None),
    ("POST", "/rebuild", {}),
    ("POST", "/rebuild-template", {}),
    # preview (15)
    ("POST", "/preview", {}),
    ("GET", "/preview", None),
    ("DELETE", "/preview", None),
    ("POST", "/preview/runs", {"input": "hi"}),
    ("GET", "/preview/runs/run_1", None),
    ("POST", "/preview/conversations", {}),
    ("POST", "/preview/conversations/c1/messages", {"message": "hi"}),
    ("DELETE", "/preview/memory", None),
    ("POST", "/preview/tasks", {}),
    ("GET", "/preview/tasks", None),
    ("GET", "/preview/tasks/t1", None),
    ("GET", "/preview/tasks/t1/items", None),
    ("POST", "/preview/tasks/t1/cancel", {}),
    ("GET", "/preview/tasks/t1/events", None),
    ("POST", "/preview/restart", {}),
    # activity
    ("GET", "/runs", None),
    ("GET", "/runs/run_1", None),
    ("GET", "/tasks", None),
    ("GET", "/tasks/t1", None),
]
IDS = [f"{m} {p or '/'}" for m, p, _ in ROUTES]


async def _call(client, method: str, url: str, body):
    if body is None:
        return await client.request(method, url)
    return await client.request(method, url, json=body)


async def _shared(app):
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid, status="conversing")
    helper, hid = await _join(app, owner, pid)
    return owner, oid, helper, hid, pid


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=IDS)
async def test_collaborator_gets_what_the_owner_gets(app, upstream_mock, method, path, body):
    Script(upstream_mock)  # a builder turn answers "done"
    owner, _oid, helper, _hid, pid = await _shared(app)
    url = f"/api/projects/{pid}{path}"
    as_helper = await _call(helper, method, url, body)
    as_owner = await _call(owner, method, url, body)
    assert as_owner.status_code != 404 or as_owner.json().get("detail") != "Not found"
    assert as_helper.status_code == as_owner.status_code, (as_helper.text, as_owner.text)
    if as_helper.status_code >= 400:
        assert as_helper.json() == as_owner.json()


@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=IDS)
async def test_stranger_still_404(app, upstream_mock, method, path, body):
    Script(upstream_mock)
    _owner, _oid, _helper, _hid, pid = await _shared(app)
    stranger, _ = await _login(app)
    r = await _call(stranger, method, f"/api/projects/{pid}{path}", body)
    assert (r.status_code, r.json()) == (404, {"detail": "Not found"})


async def test_builder_turn_cost_lands_on_owner(app, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    _owner, oid, helper, _hid, pid = await _shared(app)
    r = await helper.post(f"/api/projects/{pid}/messages", json={"text": "An FAQ bot"})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        events = (await s.scalars(select(UsageEvent))).all()
    assert events and all(ev.owner_id == oid for ev in events)


async def test_collaborator_usage_is_the_owners(app, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    owner, _oid, helper, _hid, pid = await _shared(app)
    assert (await helper.post(f"/api/projects/{pid}/messages", json={"text": "x"})).status_code
    seen = (await helper.get(f"/api/projects/{pid}/usage")).json()
    assert seen == (await owner.get(f"/api/projects/{pid}/usage")).json()


async def test_collaborator_test_session_runs_as_the_owner(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    helper, _hid = await _join(app, owner, pid)
    r = await helper.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    container = fake_target.containers[f"zl-preview-{pid}"]
    assert container.labels["zerolag.owner"] == oid
    [token] = await _tokens(app, oid)
    assert token.owner_id == oid
    r = await helper.post(f"/api/projects/{pid}/preview/runs", json={"input": "refund"})
    assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
    assert (await owner.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"
    assert (await helper.delete(f"/api/projects/{pid}/preview")).status_code == 200
