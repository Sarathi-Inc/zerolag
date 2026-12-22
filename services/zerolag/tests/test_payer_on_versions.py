"""Follow-up work bills whoever started it (Level 10, 2c): a plan version and a build keep the
co-editor who approved or started them, so work that starts later is on their account: a
rebuild check the watcher starts, an AI employee's tests after a co-editor puts its plan live,
a team build (and its retry), and a skills change. Automatic Level 8 work stays the owner's."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_employees import employee_prd
from test_builder_loop import Script, _msg, tool
from test_coeditor_access import _coedit
from test_coeditor_builder import SHORTER, _employee_shared
from test_coeditors import _agent as _bare_agent
from test_coeditors import _colleague, _user
from test_generate_build import PRD, _login, settle
from test_level8_rebuild_check import _agent, _version
from test_skills_attach import _approved_ready, _skills
from test_team_build import _ids, _tb, _team_lead
from test_team_builder_tools import _io, _new

from zerolag.accounts.models import User
from zerolag.autonomy import pools, watcher
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import SkillRef
from zerolag.employees.identity import activate
from zerolag.feedback import sorter
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.orgs import shares
from zerolag.orgs.service import OrgError
from zerolag.skills import attach
from zerolag.versions import rebuild_check, runs
from zerolag.versions.models import AgentChange, AgentVersion, SavedCase


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class _Payers:
    """Records the `payer_id` each call is given (None: the owner's)."""

    def __init__(self, result=None):
        self.seen: list[str | None] = []
        self.result = result

    async def __call__(self, *a, **kw):
        self.seen.append(kw.get("payer_id"))
        return self.result


async def _plan(app, pid: str, version: int) -> PrdVersion:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(PrdVersion).where(PrdVersion.project_id == pid, PrdVersion.version == version)
        )


async def _editor_build(app, pid: str, payer_id: str | None) -> str:
    """A build started by `payer_id` (a co-editor; None: the owner), finished ready while the
    agent's run slot is busy, so its rebuild check waits for the watcher."""
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid, with_for_update=True)
        build = await build_mod.start_build(
            app, s, project, 1, keep_status=True, spawn=False, payer_id=payer_id
        )
        bid = build.id
    build_mod._running.discard(pid)
    assert runs.reserve(pid)  # the slot is busy when the build finishes
    try:
        await build_mod._finish(app, pid, bid, None, "ready", None, payer_id=payer_id)
        await rebuild_check.wait_idle()
    finally:
        runs.release(pid)
    return bid


async def test_watcher_rebuild_check_bills_version_payer(app, monkeypatch):
    app.state.settings = app.state.settings.model_copy(update={"rebuild_check_on_build": True})
    owner, _oid, pid = await _agent(app, cases=1)
    _editor, eid = await _coedit(app, owner, pid)
    bid = await _editor_build(app, pid, eid)
    async with app.state.sessionmaker() as s:
        assert (await s.get(Build, bid)).payer_id == eid  # stored where the build started
    assert (await _version(app, pid, 2)).check_status == "pending"  # left for the watcher

    payers = _Payers(result=[])
    monkeypatch.setattr(rebuild_check, "run_saved", payers)
    await watcher._start_checks(app, pid)
    await rebuild_check.wait_idle()
    assert (await _version(app, pid, 2)).check_status == "done"
    assert payers.seen == [eid, eid]  # both sides of the check, on the co-editor

    # a payer whose account is gone: the owner pays
    async with app.state.sessionmaker() as s:
        (await s.get(AgentVersion, (await _version(app, pid, 2)).id)).check_status = "pending"
        await s.delete(await s.get(User, eid))
        await s.commit()
        assert (await s.get(Build, bid)).payer_id is None
    payers.seen.clear()
    await watcher._start_checks(app, pid)
    await rebuild_check.wait_idle()
    assert payers.seen == [None, None]
    await owner.aclose()


async def test_editor_employee_plan_test_writing_bills_editor(app, kdb, upstream_mock, monkeypatch):
    Script(upstream_mock, _msg([tool("submit_prd", employee_prd(employee=SHORTER))]))
    _owner, oid, editor, eid, pid = await _employee_shared(app, _coedit)
    seen: list[tuple] = []
    monkeypatch.setattr(
        pools,
        "after_plan_version",
        lambda _app, project_id, owner_id, payer_id=None: seen.append((owner_id, payer_id)),
    )
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "Shorter, please"})
    assert r.status_code == 200, r.text
    r = await editor.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    assert seen == [(oid, eid)]  # its Hidden and Core tests are written on the co-editor
    assert (await _plan(app, pid, 2)).payer_id == eid


async def test_team_build_and_skills_attach_bill_starter(app, kdb, monkeypatch):
    fail: set[str] = set()
    builds = _Payers()

    async def run_build(app_, project_id, build_id, slots=None, candidate=False, **kw):
        """Finishes each build at once (failed for a project in `fail`), as `run_build` does:
        with the payer it was given."""
        await builds(**kw)
        failed = project_id in fail
        try:
            await build_mod._finish(
                app_,
                project_id,
                build_id,
                None,
                "build_failed" if failed else "ready",
                "Failed." if failed else None,
                actor=kw.get("actor", "owner"),
                payer_id=kw.get("payer_id"),
            )
        finally:
            build_mod._running.discard(project_id)

    monkeypatch.setattr(build_mod, "run_build", run_build)
    tests_for: list[tuple] = []
    monkeypatch.setattr(
        pools,
        "after_plan_version",
        lambda _app, project_id, owner_id, payer_id=None: tests_for.append((project_id, payer_id)),
    )
    owner, oid = await _login(app)
    lead_id = await _team_lead(
        app, oid, [_new("a"), _new("e")], {"a": _io("Writer"), "e": employee_prd(name="Res")}
    )
    ids = await _ids(app, lead_id)
    editor, eid = await _coedit(app, owner, lead_id)
    fail.add(ids["a"])
    r = await editor.post(f"/api/projects/{lead_id}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert (await _tb(app, lead_id)).status == "failed"
    for pid in (lead_id, ids["a"], ids["e"]):  # who approved them is kept on each plan
        assert (await _plan(app, pid, 1)).payer_id == eid
    async with app.state.sessionmaker() as s:
        [first] = await s.scalars(select(Build).where(Build.project_id == ids["a"]))
        assert first.payer_id == eid

    # the owner's Try again is the owner's own: what it builds and the tests it writes are on
    # the owner; the first build, from the co-editor's approval, stays the co-editor's
    fail.clear()
    r = await owner.post(f"/api/projects/{lead_id}/team-build/retry", json={})
    assert r.status_code == 200, r.text
    await settle()
    assert (await _tb(app, lead_id)).status == "ready"
    assert builds.seen == [eid, None]
    async with app.state.sessionmaker() as s:
        rows = list(
            await s.scalars(
                select(Build).where(Build.project_id == ids["a"]).order_by(Build.created_at)
            )
        )
        assert [b.payer_id for b in rows] == [eid, None]
    assert sorted(tests_for) == sorted([(ids["a"], None), (ids["e"], None), (lead_id, None)])

    # a skills change starts a build (or an employee's tests) on whoever set them
    builds.seen.clear()
    tests_for.clear()
    await _skills(app, oid)
    chat = await _approved_ready(app, oid)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, chat, with_for_update=True)
        refs = [SkillRef(name="lead-follow-up", version=1)]
        version = await attach.set_skills(app, s, project, refs, payer_id=eid)
        await s.commit()
    await settle()
    assert (await _plan(app, chat, version)).payer_id == eid
    assert builds.seen == [eid]
    async with app.state.sessionmaker() as s:
        newest = await build_mod.latest_build(s, chat)
        assert newest.payer_id == eid

    data = {**employee_prd(), "modelTier": PRD["modelTier"], "version": 1, "changed": []}
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=oid, title="Inbox", prompt="x", status="ready")
        s.add(p)
        await s.flush()
        s.add(PrdVersion(project_id=p.id, owner_id=oid, version=1, data=data))
        await s.flush()
        await activate(s, p, 1)
        await s.commit()
        emp = p.id
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, emp, with_for_update=True)
        refs = [SkillRef(name="lead-follow-up", version=2)]
        version = await attach.set_skills(app, s, project, refs, payer_id=eid)
        await s.commit()
    assert (await _plan(app, emp, version)).payer_id == eid
    assert tests_for == [(chat, eid), (emp, eid)]  # the new build's tests, then the employee's
    await owner.aclose()
    await editor.aclose()


async def test_level8_still_bills_owner(app, monkeypatch):
    """The owner's own rebuild, checked later by the watcher, is the owner's; an improver's
    candidate build never takes a co-editor's payer from the build it starts from."""
    app.state.settings = app.state.settings.model_copy(update={"rebuild_check_on_build": True})
    owner, _oid, pid = await _agent(app, cases=1)
    _editor, eid = await _coedit(app, owner, pid)
    await _editor_build(app, pid, eid)  # the live build is the co-editor's
    payers = _Payers(result=[])
    monkeypatch.setattr(rebuild_check, "run_saved", payers)
    await watcher._start_checks(app, pid)
    await rebuild_check.wait_idle()
    payers.seen.clear()

    bid = await _editor_build(app, pid, None)  # the owner's own rebuild
    async with app.state.sessionmaker() as s:
        assert (await s.get(Build, bid)).payer_id is None
    await watcher._start_checks(app, pid)
    await rebuild_check.wait_idle()
    assert (await _version(app, pid, 3)).check_status == "done"
    assert payers.seen == [None, None]

    async def idle(app_, project_id, build_id, slots=None, candidate=False, **kw):
        await build_mod._finish(app_, project_id, build_id, None, "ready", None, candidate=True)
        build_mod._running.discard(project_id)

    monkeypatch.setattr(build_mod, "run_build", idle)
    candidate = await build_mod.build_candidate(app, pid, 1, {"prompt.md": "Be kind."})
    assert candidate.payer_id is None
    await owner.aclose()


async def test_cap_refusal_leaves_collaborator_row(app):
    from zerolag.sharing.models import ProjectCollaborator

    async with app.state.sessionmaker() as db:
        priya = await _user(db, "priya@x.io")
        p = await _bare_agent(db, priya)
        for i in range(10):
            person = await _colleague(db, priya, f"c{i}@x.io")
            await shares.share(db, priya, "agent", p.id, "person", person.id, "edit")
        helper = await _colleague(db, priya, "helper@x.io")
        db.add(ProjectCollaborator(project_id=p.id, user_id=helper.id, added_by=priya.id))
        await db.flush()
        with pytest.raises(OrgError) as e:
            await shares.share(db, priya, "agent", p.id, "person", helper.id, "edit")
        assert e.value.status == 409
        # the cap refused: they stay the collaborator they were
        assert await db.get(ProjectCollaborator, (p.id, helper.id)) is not None


async def test_editors_token_rating_case_is_labelled_theirs(app):
    """A saved case the sorter makes from a co-editor's personal-token rating is the co-editor's
    on its Changes line (still a token's case, as Level 8 reads it)."""
    owner, oid = await _login(app)
    async with app.state.sessionmaker() as s:
        p = Project(owner_id=oid, title="Bot", prompt="x", status="ready")
        s.add(p)
        await s.commit()
        pid = p.id
    _editor, eid = await _coedit(app, owner, pid)
    sealed = fb_store.seal_content({"correction": "Say sorry."}, app.state.settings)
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid, owner_id=oid, source="token", rater_id=eid, origin="test",
            run_id="run_tok", rating="down", content_ciphertext=sealed,
        )  # fmt: skip
        s.add(item)
        await s.flush()
        project = await s.get(Project, pid)
        case = {"example": 0, "input": "Token case", "checks": [{"kind": "contains", "value": "x"}]}
        verdict = {"label": "fix", "reason": "r", "duplicateOf": None, "draft": case}
        await sorter._apply(s, app.state.settings, project, item, verdict)
        await s.commit()
        assert item.status == "case_added", item.status_note
        change = await s.scalar(
            select(AgentChange).where(
                AgentChange.project_id == pid, AgentChange.kind == "case_added"
            )
        )
        assert (change.actor, change.actor_id) == ("editor", eid)
        row = await s.get(SavedCase, item.case_id)
        assert row.source == "token"
    await owner.aclose()
