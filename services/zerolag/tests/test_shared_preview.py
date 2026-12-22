"""Level 10 plan 2c, Task 3: the Try page for shared chat and io agents. Everyone who may use
a built chat or io agent gets their own test session (key, token, memory; inside Zerolag, at a
native scope of its own), keyed (project, person), paid by them; the owner's and co-editors' sessions never stop each other's.
Task agents stay the owner's and co-editors'; a withdrawn share ends the person's session."""

from agents.native_helpers import _close_native, settings  # noqa: F401  (fixtures)
from sqlalchemy import select
from test_coeditor_access import _coedit, _use
from test_coeditor_spend import _spent_by, _tokens_of
from test_generate_build import _login
from test_runtime_preview import Upstream as PreviewUpstream
from test_runtime_preview import (
    _ready_project,
    _ready_task_project,
    agents,  # noqa: F401  (fixture)
    stub,  # noqa: F401  (fixture)
)

from zerolag.agents import router as native_router
from zerolag.agents.scope import AgentScope, parse
from zerolag.knowledge.tool import project_id_for
from zerolag.orgs.models import Share
from zerolag.runtime import preview
from zerolag.runtime.models import AgentRuntime

NOT_FOUND = {"detail": "Not found"}


async def _sessions(app, pid: str) -> dict[str, dict[str, str]]:
    """Every running chat or io test session of this project (served inside Zerolag, no
    container): its native name -> the env the target reports for it."""
    out: dict[str, dict[str, str]] = {}
    for (project_id, _who), session in list(app.state.previews.items()):
        name = session.container
        if project_id == pid and await app.state.target.status(name) == "running":
            out[name] = await app.state.target.env(name) or {}
    return out


def _containers(fake_target, pid: str) -> dict[str, dict[str, str]]:
    """Every running preview container of this project (a task agent's): name -> env."""
    return {
        name: c.env
        for name, c in fake_target.containers.items()
        if name.startswith(f"zl-preview-{pid}") and c.status == "running"
    }


async def _records(app, pid: str) -> set[str]:
    from zerolag.runtime.models import PreviewRecord

    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(PreviewRecord.person_id).where(PreviewRecord.project_id == pid)
        )
        return set(rows)


async def _runs_in(app, pid: str, session: str) -> int:
    """The runs kept at one test session's native scope."""
    from sqlalchemy import func

    from zerolag.agents.models import NativeRun

    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(func.count())
            .select_from(NativeRun)
            .where(NativeRun.project_id == pid, NativeRun.env == "preview")
            .where(NativeRun.session == session)
        )


async def _share_id(app, pid: str) -> str:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(Share.id).where(Share.thing_id == pid, Share.audience_kind == "organisation")
        )


async def test_use_share_person_gets_own_preview_paid_by_them(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    person, uid = await _use(app, owner, pid)
    # the shared list tells the Studio what the Try page needs, nothing of the plan beyond it
    [row] = (await person.get("/api/projects/shared")).json()
    assert (row["id"], row["access"], row["isEmployee"]) == (pid, "use", False)
    assert row["tryPage"] == {"template": "chat", "hasMemory": False}
    assert set(row) == {"id", "title", "status", "runs_week", "ownerEmail", "isEmployee",
                        "access", "tryPage"}  # fmt: skip
    r = await person.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "running"
    [token] = await _tokens_of(app, uid, "preview")
    # the person's own token: their account and caps; the project, never the owner's runtime
    assert (token.owner_id, token.agent_id, token.actor_user_id) == (uid, pid, None)
    assert await _tokens_of(app, oid, "preview") == []
    [(name, env)] = (await _sessions(app, pid)).items()
    assert name == AgentScope(pid, "preview", session=token.id).name()  # their session's scope
    assert env["AGENT_API_KEY"] == app.state.preview_keys[(pid, uid)]
    assert app.state.previews[(pid, uid)].owner_id == oid  # the owner's agent
    assert fake_target.containers == {}  # inside Zerolag: no container
    r = await person.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
    assert ("preview", pid, None) in await _spent_by(app, uid)
    assert await _spent_by(app, oid) == set()
    assert (await person.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"
    # the owner's own Try page has no session: the person's is theirs only
    assert (await owner.get(f"/api/projects/{pid}/preview")).json()["status"] == "stopped"
    r = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == "Start a test session first."
    assert await _records(app, pid) == {uid}
    # a use share opens only the Try page: the agent's other routes stay not found
    for path in ("", "/runs", "/feedback", "/changes"):
        r = await person.get(f"/api/projects/{pid}{path}")
        assert (r.status_code, r.json()) == (404, NOT_FOUND), path
    assert (await person.delete(f"/api/projects/{pid}/preview")).status_code == 200
    assert await _sessions(app, pid) == {}
    [token] = await _tokens_of(app, uid, "preview")
    assert token.revoked_at is not None
    for c in (owner, person):
        await c.aclose()


async def test_owner_and_editor_sessions_dont_stop_each_other(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    person, uid = await _use(app, owner, pid)
    people = {oid: owner, eid: editor, uid: person}
    for c in people.values():
        assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    running = await _sessions(app, pid)
    assert len(running) == 3  # one session per person
    keys = {app.state.preview_keys[(pid, who)] for who in people}
    assert len(keys) == 3 and keys == {env["AGENT_API_KEY"] for env in running.values()}
    assert len({env["MODEL_API_KEY"] for env in running.values()}) == 3
    assert await _records(app, pid) == set(people)
    for who in people:  # each name resolves to that person's session; runs count against them
        session = app.state.previews[(pid, who)]
        resolved = await native_router.resolve(app, parse(session.container))
        assert resolved is not None and resolved.payer_id == who
        assert resolved.model_token == session.model_token
    for who, c in people.items():
        r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
        assert r.status_code == 200, (who, r.text)
        [token] = await _tokens_of(app, who, "preview")
        assert token.revoked_at is None
    # the owner ends theirs: the co-editor's and the person's go on, with their runs
    sessions = {who: app.state.previews[(pid, who)].token_id for who in people}
    assert all([await _runs_in(app, pid, sessions[who]) for who in people])
    assert (await owner.delete(f"/api/projects/{pid}/preview")).status_code == 200
    assert await _runs_in(app, pid, sessions[oid]) == 0
    assert await _runs_in(app, pid, sessions[eid]) == await _runs_in(app, pid, sessions[uid]) == 1
    assert len(await _sessions(app, pid)) == 2
    for who, c in ((eid, editor), (uid, person)):
        assert (await c.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"
        r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
        assert r.status_code == 200, (who, r.text)
    # the owner starting again doesn't bump anyone either
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert len(await _sessions(app, pid)) == 3
    # a new version (revert, release) stops every session: the next message starts on it
    await preview.stop_preview(app, pid)
    assert await _sessions(app, pid) == {} and await _records(app, pid) == set()
    for c in people.values():
        await c.aclose()


async def test_task_agent_refuses_use_share_preview(app, fake_target, stub):  # noqa: F811
    owner, oid = await _login(app)
    pid, _bid = await _ready_task_project(app, oid)
    person, _uid = await _use(app, owner, pid)
    [row] = (await person.get("/api/projects/shared")).json()
    assert row["tryPage"] is None  # no Try page for them
    for method, path, body in [
        ("POST", "/preview", {}),
        ("GET", "/preview", None),
        ("DELETE", "/preview", None),
        ("POST", "/preview/tasks", {"input": "x"}),
        ("POST", "/preview/restart", {}),
    ]:
        r = await person.request(method, f"/api/projects/{pid}{path}", json=body)
        assert (r.status_code, r.json()) == (404, NOT_FOUND), path
    assert _containers(fake_target, pid) == {}
    # a co-editor still tries it, in a session and volume of their own
    editor, eid = await _coedit(app, owner, pid)
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert (await editor.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    volumes = {
        tuple(c.volumes)
        for n, c in fake_target.containers.items()
        if n.startswith(f"zl-preview-{pid}")
    }
    assert len(volumes) == 2
    assert app.state.previews[(pid, eid)].task and app.state.previews[(pid, oid)].task
    for c in (owner, person, editor):
        await c.aclose()


async def test_knowledge_search_from_person_preview_works(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    person, uid = await _use(app, owner, pid)
    stranger, sid = await _login(app)
    assert (await person.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    [token] = await _tokens_of(app, uid, "preview")
    async with app.state.sessionmaker() as s:
        runtime = await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
        # the person's token reaches the agent's knowledge through their share
        assert await project_id_for(s, uid, token.agent_id) == pid
        # a runtime id resolves to its project, then the person's reach is checked
        assert await project_id_for(s, oid, runtime.id) == pid
        assert await project_id_for(s, uid, runtime.id) == pid
        assert await project_id_for(s, sid, runtime.id) is None
        assert await project_id_for(s, sid, pid) is None
    for c in (owner, person, stranger):
        await c.aclose()


async def test_withdraw_stops_person_session(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    person, uid = await _use(app, owner, pid)
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert (await person.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    r = await owner.delete(f"/api/shares/{await _share_id(app, pid)}")
    assert r.status_code == 204, r.text
    # the person's next message is refused, and their session goes with it
    r = await person.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert (r.status_code, r.json()) == (404, NOT_FOUND)
    assert (pid, uid) not in app.state.previews and (pid, uid) not in app.state.preview_keys
    [token] = await _tokens_of(app, uid, "preview")
    assert token.revoked_at is not None
    assert await _records(app, pid) == {oid}
    assert len(await _sessions(app, pid)) == 1  # the owner's goes on
    r = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 200, r.text

    # shared again and withdrawn while the person is away: the reaper ends it
    from test_coeditor_access import _share

    await _share(app, pid, uid, "use")
    assert (await person.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    assert len(await _sessions(app, pid)) == 2
    r = await owner.delete(f"/api/shares/{await _share_id(app, pid)}")
    assert r.status_code == 204
    await preview.reap(app)
    assert (pid, uid) not in app.state.previews
    assert all(t.revoked_at is not None for t in await _tokens_of(app, uid, "preview"))
    assert await _records(app, pid) == {oid}
    assert (pid, oid) in app.state.previews
    for c in (owner, person):
        await c.aclose()


async def test_share_task_agent_for_use_refused(app, kdb):
    owner, oid = await _login(app)
    task_pid, _ = await _ready_task_project(app, oid)
    chat_pid, _ = await _ready_project(app, oid)
    unbuilt, _ = await _ready_project(app, oid, status="conversing")

    async def put(pid, audience="organisation"):
        return await owner.put(f"/api/agents/{pid}/shares", json={"audience": audience})

    r = await put(task_pid)
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "Task agents can't be shared for use yet."},
    )
    r = await put(unbuilt)
    assert r.status_code == 409
    assert r.json() == {"detail": "Build the agent before you share it."}
    r = await put(chat_pid)
    assert r.status_code == 200, r.text
    assert [s["level"] for s in r.json()["shares"]] == ["use"]
    assert (await put(chat_pid, "only_me")).json()["shares"] == []
    # withdrawing is never refused
    assert (await put(task_pid, "only_me")).status_code == 200
    await owner.aclose()


async def test_own_limit_in_own_session_is_never_the_owners(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    """A person's (or a co-editor's) own cap refusing their own session reads as their own
    limit: never as the owner's, and with no amount."""
    from test_coeditor_spend import _cap

    from zerolag.proxy.limits import OWN_LIMIT_MESSAGE, OWNER_LIMIT_MESSAGE

    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    person, uid = await _use(app, owner, pid)
    for who, c in ((uid, person), (eid, editor)):
        assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
        await _cap(app, who, "0")
        r = await c.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
        assert r.status_code == 200, r.text
        assert OWN_LIMIT_MESSAGE in r.text, r.text
        assert OWNER_LIMIT_MESSAGE not in r.text and "$0.00" not in r.text
    # the owner's own refusal in their own session is theirs to read, as before
    assert (await owner.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    await _cap(app, oid, "0")
    r = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert "spending limit of $0.00" in r.text and OWN_LIMIT_MESSAGE not in r.text
    for c in (owner, editor, person):
        await c.aclose()


async def test_person_names_are_dns_safe_and_task_volume_goes_with_the_session(
    app,
    fake_target,
    stub,  # noqa: F811
):
    owner, oid = await _login(app)
    pid, _bid = await _ready_task_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    assert (await editor.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    session = app.state.previews[(pid, eid)]
    [volume] = session.volumes
    for name in (session.container, volume):
        assert "." not in name and len(name) <= 63
        assert all(ch.isalnum() or ch in "-_" for ch in name), name
    assert volume in fake_target.volumes
    assert (await editor.delete(f"/api/projects/{pid}/preview")).status_code == 200
    assert volume not in fake_target.volumes  # a co-editor's volume doesn't outlive it
    for c in (owner, editor):
        await c.aclose()


async def test_person_preview_approval_is_on_their_approvals_page(app):
    """An approval the person's own test session asks for (their token: owner = person, agent
    = the project) is theirs, named after the shared agent; the owner never sees it."""
    from test_home_routes import _approval

    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    person, uid = await _use(app, owner, pid)
    async with app.state.sessionmaker() as s:
        s.add(_approval(uid, agent=pid))
        await s.commit()
    [mine] = (await person.get("/api/approvals")).json()["approvals"]
    assert (mine["agent_id"], mine["agent_name"]) == (pid, "Refund helper")
    assert (await owner.get("/api/approvals")).json()["approvals"] == []
    for c in (owner, person):
        await c.aclose()
