"""Try sessions for task agents, inside Zerolag: no image, container or volume. A task build's
session is served by the native router at its own `preview` scope (named after its model
token), so its tasks are rows of that scope and run on Zerolag's DBOS. "Simulate a restart"
restarts each running task from its checkpoint (`durable.restart_task`: no step runs twice);
ending the session cancels its tasks (status first, then their workflows) and removes the
scope's rows; on startup every Try session's and build check's task rows go. A co-editor's
session is their own (token, scope, cost), and the per-owner task ceiling counts its payer.
"""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import func, select
from test_coeditor_access import _coedit
from test_runtime_preview import _login, _ready_task_project

from agents.fakes import MODEL_URL, TOOLS_URL, FakeGateway, FakeModel, tool_use, wants
from agents.native_helpers import _close_native  # noqa: F401  (fixture)
from agents.task.conftest import make_project, new_task, store_for
from zerolag.agents.models import NativeTask
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import durable
from zerolag.agents.task.store import TERMINAL
from zerolag.proxy.tokens import ModelToken
from zerolag.runtime import preview
from zerolag.runtime.target import FakeTarget

REPORT = "# Report\n\nDone.\n\n## Sources\n\n- https://shop.example"


def finish(report: str = REPORT, delay: float = 0.0):
    reply = wants(tool_use("finish", {"report": report}))
    return {**reply, "delay": delay} if delay else reply


def note(text: str = "A fact.", delay: float = 0.0):
    reply = wants(tool_use("write_note", {"text": text, "sources": ["https://shop.example"]}))
    return {**reply, "delay": delay} if delay else reply


@pytest.fixture
def no_containers(fake_target: FakeTarget, monkeypatch):
    async def refuse(*args, **kwargs):
        raise AssertionError("a task Try session built an image or started a container")

    monkeypatch.setattr(fake_target, "build", refuse)
    monkeypatch.setattr(fake_target, "run", refuse)


@pytest.fixture
async def model(running):
    """The Try sessions' agents call a scripted model and tool gateway (set before any agent
    app is made: the router passes these clients to each app it makes)."""
    fake, gw = FakeModel(), FakeGateway()
    model_http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(fake.handler), base_url=MODEL_URL
    )
    tools_http = httpx2.AsyncClient(transport=httpx2.MockTransport(gw.handler), base_url=TOOLS_URL)
    before = (running.state.native_model_http, running.state.native_tools_http)
    running.state.native_model_http, running.state.native_tools_http = model_http, tools_http
    yield fake
    running.state.native_model_http, running.state.native_tools_http = before
    await model_http.aclose()
    await tools_http.aclose()


async def _until(check, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def _scope_tasks(app, scope: AgentScope) -> list[NativeTask]:
    async with app.state.sessionmaker() as s:
        q = select(NativeTask).where(
            NativeTask.project_id == scope.project_id,
            NativeTask.env == scope.env,
            NativeTask.session == scope.session,
        )
        return list((await s.scalars(q)).all())


async def _get(c, pid: str, task_id: str) -> dict:
    r = await c.get(f"/api/projects/{pid}/preview/tasks/{task_id}")
    assert r.status_code == 200, r.text
    return r.json()


async def _done(c, pid: str, task_id: str, timeout: float = 20.0) -> dict:
    async def check():
        task = await _get(c, pid, task_id)
        return task if task["status"] in TERMINAL else None

    return await _until(check, timeout)


async def _status(wid: str) -> str | None:
    from dbos import DBOS

    status = await DBOS.get_workflow_status_async(wid)
    return status.status if status is not None else None


async def test_try_task_native(running, model, fake_target, no_containers):
    app = running
    c, owner = await _login(app)
    pid, build_id = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    expires = datetime.fromisoformat(r.json()["expiresAt"])
    assert timedelta(minutes=34) < expires - datetime.now(UTC) <= timedelta(minutes=35)
    session = app.state.previews[(pid, owner)]
    assert session.task and session.volumes == {} and session.plan_minutes == 30
    assert session.container == AgentScope(pid, "preview", session=session.token_id).name()
    assert fake_target.containers == {} and fake_target.volumes == {}
    [token] = [t for t in await _tokens(app, owner) if t.purpose == "preview"]
    assert token.id == session.token_id and token.long_running is True
    assert token.max_tool_calls == 40 and token.tools == ["calculator"]
    assert (await c.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"

    model.replies = [finish()]
    base = f"/api/projects/{pid}/preview/tasks"
    made = await c.post(base, json={"input": "Compare refunds.", "limits": {"time_minutes": 30}})
    assert made.status_code == 202, made.text
    task_id = made.json()["id"]
    # the Try tab's 15-minute cap still applies, inside Zerolag as in a container
    assert made.json()["limits"]["time_minutes"] == 15
    done = await _done(c, pid, task_id)
    assert done["status"] == "succeeded" and done["result"] == REPORT
    # the task is a row of the session's own scope, on its build
    [row] = await _scope_tasks(app, AgentScope(pid, "preview", session=session.token_id))
    assert row.id == task_id and row.build_id == build_id
    # its model token is always the session's; a Try agent has no webhook secret
    ctx = await durable.task_ctx(app, task_id)
    assert ctx.model_token == session.model_token and ctx.webhook_secret is None
    hooked = await c.post(base, json={"input": "x", "webhook_url": "https://hooks.example/a"})
    assert hooked.status_code == 400, hooked.text

    listed = await c.get(base, params={"limit": "5"})
    assert listed.status_code == 200 and [t["id"] for t in listed.json()["tasks"]] == [task_id]
    assert (await c.get(f"{base}/{task_id}/items")).status_code in (200, 400)
    events = await c.get(f"{base}/{task_id}/events")
    assert events.status_code == 200, events.text
    assert events.headers["content-type"].startswith("text/event-stream")
    assert "event: status" in events.text
    cancel = await c.post(f"{base}/{task_id}/cancel", json={})
    assert cancel.status_code == 200 and cancel.json()["status"] == "succeeded"  # ended already
    assert (await c.get(f"{base}/task_missing")).status_code == 404
    assert fake_target.containers == {}
    await c.aclose()


async def test_simulate_restart_resumes_from_checkpoint(running, model, fake_target, no_containers):
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    model.replies = [note(delay=1.0), finish()]
    r = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": "Compare refunds."})
    assert r.status_code == 202, r.text
    task_id = r.json()["id"]
    await _until(lambda: _true(model.in_flight >= 1))  # the first turn is running

    restarted = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["status"] == "running"
    done = await _done(c, pid, task_id)
    assert done["status"] == "succeeded" and done["result"] == REPORT
    [row] = await _scope_tasks(app, AgentScope(pid, "preview", session=_session(app, pid, owner)))
    assert row.workflow_id == f"{task_id}@r1"  # forked from its checkpoint
    assert len(model.requests) == 2  # the turn in flight ran once, then the next
    assert (pid, owner) in app.state.previews  # the session, its keys and token stay
    await c.aclose()


async def test_restart_with_no_running_task_is_fine(running, model, no_containers):
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    assert r.status_code == 200 and r.json()["status"] == "running"
    await c.aclose()


async def test_a_restart_dbos_cant_take_keeps_the_session(running, model, monkeypatch):
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200

    async def down(app_, scope):
        raise RuntimeError("DBOS is stopping")

    monkeypatch.setattr(durable, "restart_scope", down)
    r = await c.post(f"/api/projects/{pid}/preview/restart", json={})
    assert r.status_code == 503
    assert r.json() == {
        "detail": "Zerolag couldn't restart your agent's tasks — try again in a minute."
    }
    assert (pid, owner) in app.state.previews
    await c.aclose()


async def test_try_end_cancels_and_deletes(running, model, no_containers):
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    session = app.state.previews[(pid, owner)]
    scope = AgentScope(pid, "preview", session=session.token_id)
    model.replies = [note(delay=2.0), finish()]
    r = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": "Compare refunds."})
    task_id = r.json()["id"]
    queued = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": "Another."})
    assert queued.status_code == 202
    await _until(lambda: _true(model.in_flight >= 1))
    # the deployed agent's tasks of the same project are never touched
    deployed = await new_task(store_for(app, pid), "kept")

    ended = await c.delete(f"/api/projects/{pid}/preview")
    assert ended.json() == {"status": "stopped", "expiresAt": None}
    assert await _scope_tasks(app, scope) == []
    assert await _status(task_id) == "CANCELLED"
    asked = len(model.requests)
    await asyncio.sleep(2.5)  # the turn in flight ends; no further step starts
    assert len(model.requests) == asked
    assert [t.id for t in await _scope_tasks(app, AgentScope(pid, "deployed"))] == [deployed.id]
    async with app.state.sessionmaker() as s:
        token = await s.get(ModelToken, session.token_id)
        assert token.revoked_at is not None
    assert (pid, owner) not in app.state.previews
    await c.aclose()


async def test_coeditor_try_task_own_session(running, model, no_containers):
    """Level 10 2c: a co-editor's Try session is their own (token, scope, cost), never the
    owner's; and the per-owner task ceiling counts the session's payer, not the project's
    owner: the owner's running task doesn't hold the co-editor's back."""
    app = running
    app.state.settings = app.state.settings.model_copy(update={"agent_tasks_per_owner_max": 1})
    owner, oid = await _login(app)
    pid, _ = await _ready_task_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert (await editor.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    mine, theirs = app.state.previews[(pid, oid)], app.state.previews[(pid, eid)]
    assert mine.container != theirs.container and theirs.task
    async with app.state.sessionmaker() as s:
        assert (await s.get(ModelToken, theirs.token_id)).owner_id == eid  # they pay

    model.replies = [note(delay=3.0), finish(), finish()]
    first = await owner.post(f"/api/projects/{pid}/preview/tasks", json={"input": "a"})
    await _until(lambda: _true(model.in_flight >= 1))
    second = await editor.post(f"/api/projects/{pid}/preview/tasks", json={"input": "b"})
    assert second.status_code == 202, second.text
    # the owner's slot is taken; the co-editor's task starts on their own ceiling
    task = await _until(lambda: _started(app, second.json()["id"]), timeout=2.0)
    assert task.session == theirs.token_id
    # each sees only their own session's tasks
    ids = [t["id"] for t in (await owner.get(f"/api/projects/{pid}/preview/tasks")).json()["tasks"]]
    assert ids == [first.json()["id"]]
    # the co-editor ending their session leaves the owner's running
    assert (await editor.delete(f"/api/projects/{pid}/preview")).status_code == 200
    assert (pid, oid) in app.state.previews
    assert len(await _scope_tasks(app, AgentScope(pid, "preview", session=mine.token_id))) == 1
    await _done(owner, pid, first.json()["id"])
    for x in (owner, editor):
        await x.aclose()


async def test_owner_task_ceiling_counts_owner_for_deployed_and_payer_for_preview(
    running, monkeypatch
):
    """Admission: a deployed task counts against the project's owner; a Try task against the
    session's payer (its model token's account), so another person's Try session never takes
    the owner's slots, nor the owner's theirs."""
    from zerolag.agents.task import admission
    from zerolag.proxy.tokens import issue_token

    monkeypatch.setitem(durable.SHAPE_WORKFLOWS, "research", "agents.task.noop_task")
    app = running
    app.state.settings = app.state.settings.model_copy(update={"agent_tasks_per_owner_max": 1})
    pid, owner = await make_project(app)
    _, editor = await make_project(app)
    async with app.state.sessionmaker() as s:
        _, mine = await issue_token(s, owner, "preview", "Test session", agent_id=pid)
        _, theirs = await issue_token(s, editor, "preview", "Test session", agent_id=pid)
        await s.commit()
    long = {"steps": 100, "delay": 0.1}
    held = await new_task(store_for(app, pid), long)  # the owner's one slot
    assert await admission.admit(app) == 1
    editor_try = await new_task(store_for(app, pid, "preview", theirs.id), long)
    owner_try = await new_task(store_for(app, pid, "preview", mine.id), long)
    deployed = await new_task(store_for(app, pid), long)
    assert await admission.admit(app) == 1
    assert await _started(app, editor_try.id) is not None  # the editor pays: their slot
    assert await _started(app, owner_try.id) is None  # the owner's slot is taken
    assert await _started(app, deployed.id) is None
    assert await _started(app, held.id) is not None
    # the editor's running Try task holds the editor's slot, never the owner's
    other_try = await new_task(store_for(app, pid, "preview", theirs.id), long)
    assert await admission.admit(app) == 0
    assert await _started(app, other_try.id) is None


async def test_startup_clears_task_rows_of_try_sessions_and_checks(running, fake_target):
    app = running
    pid, _ = await make_project(app)
    await new_task(store_for(app, pid, "preview", "mtk_old"), "a")
    await new_task(store_for(app, pid, "check", "chk_old"), "b")
    kept = await new_task(store_for(app, pid), "c")
    await preview.startup(app)
    try:
        async with app.state.sessionmaker() as s:
            rows = await s.scalars(select(NativeTask.id).where(NativeTask.project_id == pid))
            assert list(rows) == [kept.id]
    finally:
        await preview.shutdown(app)


async def test_startup_task_cleanups_are_each_tried(running, fake_target, monkeypatch):
    from zerolag.agents.task import store as task_store

    app = running
    pid, _ = await make_project(app)
    await new_task(store_for(app, pid, "check", "chk_old"), "b")
    real = task_store.delete_task_env

    async def broken(sessions, env):
        if env == "preview":
            raise RuntimeError("down")
        await real(sessions, env)

    monkeypatch.setattr(task_store, "delete_task_env", broken)
    await preview.startup(app)
    try:
        async with app.state.sessionmaker() as s:
            n = await s.scalar(
                select(func.count()).select_from(NativeTask).where(NativeTask.project_id == pid)
            )
            assert n == 0
    finally:
        await preview.shutdown(app)


async def test_try_task_needs_no_docker(running, model):
    """No Docker daemon: a task agent is still tried, inside Zerolag."""
    from zerolag.runtime.target import Unavailable

    app = running
    app.state.target.inner = Unavailable()
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    model.replies = [finish()]
    made = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": "q"})
    assert made.status_code == 202, made.text
    assert (await _done(c, pid, made.json()["id"]))["status"] == "succeeded"
    await c.aclose()


async def test_try_task_needs_the_secret_key(running, model):
    from pydantic import SecretStr

    app = running
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    r = await c.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 503 and r.json() == {"detail": "Agents need ZEROLAG_SECRET_KEY set."}
    assert (pid, owner) not in app.state.previews
    await c.aclose()


async def test_the_event_stream_passes_last_event_id(running, model, no_containers):
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    model.replies = [note(), finish()]
    made = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": "q"})
    task_id = made.json()["id"]
    await _done(c, pid, task_id)
    url = f"/api/projects/{pid}/preview/tasks/{task_id}/events"
    full = await c.get(url)
    ids = [int(x.split(": ")[1]) for x in full.text.splitlines() if x.startswith("id: ")]
    assert len(ids) >= 3 and ids == sorted(ids)
    later = await c.get(url, headers={"Last-Event-ID": str(ids[1])})
    after = [int(x.split(": ")[1]) for x in later.text.splitlines() if x.startswith("id: ")]
    assert after == ids[2:]
    await c.aclose()


async def test_activity_reads_a_native_test_session(running, model, no_containers):
    """The Activity tab's tasks of a test session: the session's own tasks, read through the
    native router (no container), with no session secret in them."""
    app = running
    c, owner = await _login(app)
    pid, _ = await _ready_task_project(app, owner)
    empty = (await c.get(f"/api/projects/{pid}/tasks")).json()
    assert empty == {"source": None, "tasks": [], "nextCursor": None, "error": None}
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    model.replies = [finish(), finish()]
    ids = []
    for text in ("first", "second"):
        made = await c.post(f"/api/projects/{pid}/preview/tasks", json={"input": text})
        ids.append(made.json()["id"])
        await _done(c, pid, ids[-1])
    body = (await c.get(f"/api/projects/{pid}/tasks")).json()
    assert body["source"] == "test" and [t["id"] for t in body["tasks"]] == ids[::-1]
    one = await c.get(f"/api/projects/{pid}/tasks/{ids[0]}")
    assert one.status_code == 200 and one.json()["events"]
    session = app.state.previews[(pid, owner)]
    key = app.state.preview_keys[(pid, owner)]
    for secret in (key, session.model_token):
        assert secret not in one.text and secret not in json.dumps(body)
    await c.aclose()


async def test_a_person_it_is_shared_with_for_use_cannot_try_a_task_agent(running, no_containers):
    from test_coeditor_access import _use

    app = running
    owner, oid = await _login(app)
    pid, _ = await _ready_task_project(app, oid)
    person, uid = await _use(app, owner, pid)
    for method, path, body in [
        ("POST", "/preview", {}),
        ("POST", "/preview/tasks", {"input": "x"}),
        ("POST", "/preview/restart", {}),
    ]:
        r = await person.request(method, f"/api/projects/{pid}{path}", json=body)
        assert (r.status_code, r.json()) == (404, {"detail": "Not found"}), path
    assert (pid, uid) not in app.state.previews
    for x in (owner, person):
        await x.aclose()


# --- helpers ----------------------------------------------------------------------------------


async def _true(value: bool) -> bool:
    return value


def _session(app, pid: str, person: str) -> str:
    return app.state.previews[(pid, person)].token_id


async def _started(app, task_id: str) -> NativeTask | None:
    async with app.state.sessionmaker() as s:
        row = await s.scalar(select(NativeTask).where(NativeTask.id == task_id))
        return row if row is not None and row.workflow_id else None


async def _tokens(app, owner_id: str) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        return list(
            (await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner_id))).all()
        )
