"""Co-editors pay for what they start: their builder turns, builds, saved test runs and preview
starts are charged to their own account and caps; automatic work (the improver) stays on the
owner. A co-editor never sees the owner's spending limit, and the owner never sees theirs."""

import asyncio
import json
from decimal import Decimal

from sqlalchemy import select
from test_builder_loop import QUESTION, Script, _msg, tool
from test_case_runs import (
    Judge,
    _key,  # noqa: F401  (autouse fixture: saved cases need a key)
)
from test_case_runs import _setup as _runs_setup
from test_coeditor_access import _coedit
from test_generate_build import _login, _project
from test_runtime_preview import Upstream as PreviewUpstream
from test_runtime_preview import (
    _ready_project,
    agents,  # noqa: F401  (fixture)
)
from test_sharing_routes_open import _learning, _shared

from zerolag.accounts.models import User
from zerolag.generate.models import Build
from zerolag.improve import run as improve_run
from zerolag.proxy.limits import COEDITOR_LIMIT_MESSAGE
from zerolag.proxy.metering import UsageEvent
from zerolag.proxy.tokens import ModelToken
from zerolag.versions import runs


async def _spent_by(app, user_id: str) -> set[tuple]:
    """(purpose, agent id, actor) of every token of `user_id` that spent something."""
    async with app.state.sessionmaker() as s:
        rows = (
            await s.execute(
                select(ModelToken.purpose, ModelToken.agent_id, ModelToken.actor_user_id)
                .join(UsageEvent, UsageEvent.token_id == ModelToken.id)
                .where(ModelToken.owner_id == user_id)
            )
        ).all()
    return {tuple(r) for r in rows}


async def _tokens_of(app, user_id: str, purpose: str) -> list[ModelToken]:
    async with app.state.sessionmaker() as s:
        rows = await s.scalars(
            select(ModelToken).where(ModelToken.owner_id == user_id, ModelToken.purpose == purpose)
        )
        return list(rows)


async def _cap(app, user_id: str, cap: str) -> None:
    async with app.state.sessionmaker() as s:
        (await s.get(User, user_id)).daily_cap_usd = Decimal(cap)
        await s.commit()


# --- builder turns ---------------------------------------------------------------------------


async def test_editor_builder_turn_charged_to_editor(app, kdb, upstream_mock):
    Script(
        upstream_mock,
        _msg([tool("ask_question", QUESTION)]),
        _msg([tool("ask_question", QUESTION)]),
    )
    owner, oid, editor, eid, pid = await _shared(app, _coedit)
    assert (await owner.post(f"/api/projects/{pid}/messages", json={"text": "A bot"})).is_success
    assert (await editor.post(f"/api/projects/{pid}/messages", json={"text": "Hi"})).is_success
    # the owner's turn is the owner's; the co-editor's is theirs, with no helper marker
    assert await _spent_by(app, oid) == {("builder", None, None)}
    assert await _spent_by(app, eid) == {("builder", None, None)}
    async with app.state.sessionmaker() as s:
        theirs = (await s.scalars(select(UsageEvent).where(UsageEvent.owner_id == eid))).all()
    assert theirs and all(u.agent_id is None for u in theirs)


async def test_outside_collaborator_turn_still_on_the_owner(app, kdb, upstream_mock):
    Script(upstream_mock, _msg([tool("ask_question", QUESTION)]))
    _owner, oid, helper, hid, pid = await _shared(app)
    assert (await helper.post(f"/api/projects/{pid}/messages", json={"text": "Hi"})).is_success
    assert await _spent_by(app, oid) == {("builder", pid, hid)}  # the helper allowance
    assert await _spent_by(app, hid) == set()


# --- builds, saved test runs and previews ----------------------------------------------------


async def test_editor_build_and_case_run_charged_to_editor(app, kdb, upstream_mock, monkeypatch):
    from test_generate_build import CASES, GOOD_PROMPT, done, settle, write
    from test_generate_build import Upstream as BuildUpstream

    BuildUpstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    owner, oid = await _login(app)
    pid = await _project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    r = await editor.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    async with app.state.sessionmaker() as s:
        build = await s.scalar(select(Build).where(Build.project_id == pid))
    assert build.status == "ready", build.error
    spent = await _spent_by(app, eid)
    assert ("builder", None, None) in spent
    assert ("preview", pid, None) in spent  # the build's test cases, on the agent
    assert await _spent_by(app, oid) == set()

    # a saved test run the co-editor starts is theirs too; the owner's stays the owner's
    seen: list[tuple] = []

    async def fake(app_, payer, *a, **k):
        seen.append((payer, k.get("actor_user_id"), k["judge"].args[1], k["scorer"].args[1]))
        return []

    monkeypatch.setattr(runs, "run_cases", fake)
    c, run_pid = await _runs_setup(app, upstream_mock, Judge())
    run_oid = (await c.get("/api/auth/me")).json()["id"]
    run_editor, run_eid = await _coedit(app, c, run_pid)
    for who in (c, run_editor):
        r = await who.post(f"/api/projects/{run_pid}/cases/runs", json={"version": 1})
        assert r.status_code == 202, r.text
        await runs.wait_idle()
    assert seen == [(run_oid, None, run_oid, run_oid), (run_eid, None, run_eid, run_eid)]


async def test_editor_case_run_token_reaches_the_agent(app):
    """A co-editor's case-run token carries the agent's project id (its knowledge resolves
    through the edit share), never the owner's runtime."""
    from test_coeditor_access import _colleague, _share

    from zerolag.generate.runner import issue_preview_token
    from zerolag.knowledge.tool import project_id_for

    owner, oid = await _login(app)
    pid = await _project(app, oid)
    _editor, eid = await _colleague(app, owner)
    _stranger, sid = await _colleague(app, owner)
    await _share(app, pid, eid)
    _, token_id = await issue_preview_token(app, eid, pid, [])
    _, stranger_token = await issue_preview_token(app, sid, pid, [])
    async with app.state.sessionmaker() as s:
        token = await s.get(ModelToken, token_id)
        other = await s.get(ModelToken, stranger_token)
        assert (token.owner_id, token.agent_id) == (eid, pid)
        assert await project_id_for(s, eid, pid) == pid
        assert other.agent_id is None  # no share: nothing of the agent's


async def test_editor_preview_start_charged_to_editor(app, upstream_mock, fake_target, agents):  # noqa: F811
    PreviewUpstream(upstream_mock)
    owner, oid = await _login(app)
    pid, _bid = await _ready_project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    r = await editor.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    [token] = await _tokens_of(app, eid, "preview")
    assert (token.agent_id, token.actor_user_id) == (pid, None)
    assert await _tokens_of(app, oid, "preview") == []
    r = await editor.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 200, r.text
    assert ("preview", pid, None) in await _spent_by(app, eid)
    # the owner's test session never runs on the co-editor's token (nor the other way round)
    assert (await owner.get(f"/api/projects/{pid}/preview")).json()["status"] == "stopped"
    r = await owner.post(f"/api/projects/{pid}/preview/runs", json={"input": "Refund please"})
    assert r.status_code == 409, r.text
    r = await owner.post(f"/api/projects/{pid}/preview", json={})
    assert r.status_code == 200, r.text
    assert len(await _tokens_of(app, oid, "preview")) == 1
    # each has their own session (2c): the owner's start leaves the co-editor's running
    [theirs] = await _tokens_of(app, eid, "preview")
    assert theirs.revoked_at is None
    assert (await editor.get(f"/api/projects/{pid}/preview")).json()["status"] == "running"


# --- automatic work stays the owner's --------------------------------------------------------


async def _improvement_spenders(app, monkeypatch) -> tuple[dict, list[str]]:
    """A co-editor's learning agent with a fix waiting, and the list every model token the
    improvement issues (the improver's, the judge's, its case runs') adds its account to."""
    from test_coeditor_access import PRIVATE

    from zerolag.feedback import store as feedback_store
    from zerolag.feedback.models import FeedbackItem
    from zerolag.generate import runner
    from zerolag.improve import improver
    from zerolag.versions import judge

    issued: list[str] = []
    for module in (improver, judge, runner):
        real = module.issue_token

        async def spy(s, owner_id, *a, _real=real, **k):
            issued.append(owner_id)
            return await _real(s, owner_id, *a, **k)

        monkeypatch.setattr(module, "issue_token", spy)
    seed = await _learning(app, _coedit)
    pid, oid, eid = seed["pid"], seed["oid"], seed["hid"]
    async with app.state.sessionmaker() as s:
        s.add(
            FeedbackItem(
                project_id=pid,
                owner_id=oid,
                source="editor",
                rater_id=eid,
                origin="test",
                run_id="r_down",
                rating="down",
                status="case_added",
                content_ciphertext=feedback_store.seal_content(
                    {**PRIVATE, "userId": None}, app.state.settings
                ),
            )
        )
        await s.commit()
    return seed, issued


async def test_improver_still_charged_to_owner(app, kdb, upstream_mock, monkeypatch):
    """Automatic improvement (Level 8's, on waiting fixes) is the owner's: every model token it
    issues is the owner's, never a co-editor's."""
    from zerolag.improve import start as improve_start

    seed, issued = await _improvement_spenders(app, monkeypatch)
    await improve_start.start(app, seed["pid"], "fixes")
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    assert issued and set(issued) == {seed["oid"]}, issued
    assert await _spent_by(app, seed["hid"]) == set()


async def test_editor_improvement_charged_to_editor(app, kdb, upstream_mock, monkeypatch):
    """An improvement a co-editor starts with Improve is theirs to pay for: every model token
    it issues is on their account, none on the owner's."""
    seed, issued = await _improvement_spenders(app, monkeypatch)
    editor, pid, oid, eid = seed["helper"], seed["pid"], seed["oid"], seed["hid"]
    r = await editor.post(f"/api/projects/{pid}/improvements", json={})
    assert r.status_code == 202, r.text
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    assert issued and set(issued) == {eid}, issued
    assert await _spent_by(app, oid) == set()


async def test_editor_retry_charged_to_editor(app, kdb, upstream_mock, monkeypatch):
    """Retry hands the co-editor to the run as its payer, as Improve does; the owner's Retry
    stays the owner's."""
    from zerolag.improve import routes as improve_routes
    from zerolag.improve.models import Improvement

    seed = await _learning(app, _coedit)
    seen: list = []

    async def failed_after_the_improver() -> None:
        async with app.state.sessionmaker() as s:
            row = await s.get(Improvement, seed["iid"])
            row.status, row.new_rules = "failed", "- Be kind."
            await s.commit()

    def fake_start(*a, **k):
        seen.append(k.get("payer_id"))
        improve_routes.runs.release(seed["pid"])

    monkeypatch.setattr(improve_routes.improve_run, "start", fake_start)
    url = f"/api/projects/{seed['pid']}/improvements/{seed['iid']}/retry"
    await failed_after_the_improver()
    r = await seed["helper"].post(url, json={})
    assert r.status_code == 202, r.text
    await failed_after_the_improver()  # failed again, so it can be tried again
    r = await seed["owner"].post(url, json={})
    assert r.status_code == 202, r.text
    assert seen == [seed["hid"], None]


# --- limits ----------------------------------------------------------------------------------


async def test_editor_never_sees_owner_limit_text(app, kdb, upstream_mock):
    Script(
        upstream_mock,
        _msg([tool("ask_question", QUESTION)]),
        _msg([tool("ask_question", QUESTION)]),
    )
    owner, oid, editor, eid, pid = await _shared(app, _coedit)
    await _cap(app, oid, "0")  # the owner is at their limit: the owner's turn is refused
    r = await owner.post(f"/api/projects/{pid}/messages", json={"text": "A bot"})
    said = r.json()["messages"][-1]["text"]
    assert "spending limit of $0.00" in said, said
    # the co-editor still builds (on their own account), and never reads the owner's limit
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "Hi"})
    assert r.status_code == 200, r.text
    assert r.json()["messages"][-1]["question"]["text"] == QUESTION["question"]
    read = json.dumps((await editor.get(f"/api/projects/{pid}")).json())
    assert "$0.00" not in read and "renews" not in read
    # at their own limit, they read a plain sentence; the owner never reads their amount
    await _cap(app, eid, "0")
    r = await editor.post(f"/api/projects/{pid}/messages", json={"text": "Again"})
    assert r.json()["messages"][-1]["text"] == COEDITOR_LIMIT_MESSAGE
    theirs = (await owner.get(f"/api/projects/{pid}")).json()["messages"]
    assert theirs[-1]["text"] == COEDITOR_LIMIT_MESSAGE


async def test_editor_build_stops_on_their_own_limit(app, kdb, upstream_mock):
    from test_generate_build import CASES, GOOD_PROMPT, done, settle, write
    from test_generate_build import Upstream as BuildUpstream

    BuildUpstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    owner, oid = await _login(app)
    pid = await _project(app, oid)
    editor, eid = await _coedit(app, owner, pid)
    await _cap(app, oid, "0")  # the owner's limit doesn't stop the co-editor's build
    await _cap(app, eid, "0")
    r = await editor.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    async with app.state.sessionmaker() as s:
        build = await s.scalar(select(Build).where(Build.project_id == pid))
    assert (build.status, build.error) == ("build_failed", COEDITOR_LIMIT_MESSAGE)
    seen = (await editor.get(f"/api/projects/{pid}")).json()["build"]["error"]
    assert seen == COEDITOR_LIMIT_MESSAGE


async def test_editor_rebuild_check_and_test_writing_charged_to_editor(app, kdb, monkeypatch):
    """A co-editor's rebuild is theirs all the way: the saved-test check on both versions and
    the agent's Hidden and Core tests written first are on their account, never the owner's."""
    from types import SimpleNamespace

    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from test_level8_rebuild_check import FILES, _agent, _version, versions_store_rows

    from zerolag.autonomy import pools
    from zerolag.autonomy.models import AgentAutonomy
    from zerolag.builder.models import Project
    from zerolag.generate import build as build_mod
    from zerolag.generate.models import BuildFile
    from zerolag.versions import rebuild_check

    app.state.settings = app.state.settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "rebuild_check_on_build": True,
            "pools_on_plan": True,
        }
    )
    owner, _oid, pid = await _agent(app, cases=1)
    await pools.wait_idle()
    async with app.state.sessionmaker() as s:
        for row in await versions_store_rows(s, pid):
            if row.pool != "learn":
                await s.delete(row)
        auto = await s.get(AgentAutonomy, pid)
        if auto is not None:
            auto.pools_status, auto.pools_error = "none", None
        await s.commit()
    _editor, eid = await _coedit(app, owner, pid)
    async with app.state.sessionmaker() as s:
        before = {t.id for t in await s.scalars(select(ModelToken))}

    def caller(app_, plaintext):  # the test writer answers with no cases
        async def call(*_a, **_k):
            return SimpleNamespace(content=[{"type": "text", "text": "[]"}])

        return call

    monkeypatch.setattr(app.state, "assistant_model_caller", caller)
    seen: list[tuple] = []

    async def fake(app_, payer, *a, **k):
        seen.append((payer, k["judge"].args[1]))
        return []

    monkeypatch.setattr(runs, "run_cases", fake)
    async with app.state.sessionmaker() as s:
        project = await s.get(Project, pid)
        b = Build(project_id=pid, owner_id=project.owner_id, prd_version=1, status="building")
        s.add(b)
        await s.flush()
        s.add_all(BuildFile(build_id=b.id, path=k, content=v) for k, v in FILES.items())
        await s.commit()
        bid = b.id
    await build_mod._finish(app, pid, bid, None, "ready", None, payer_id=eid)
    await rebuild_check.wait_idle()
    await pools.wait_idle()
    assert (await _version(app, pid, 2)).check_status == "done"
    assert seen == [(eid, eid), (eid, eid)]  # the check ran both versions on the co-editor
    async with app.state.sessionmaker() as s:
        issued = [t for t in await s.scalars(select(ModelToken)) if t.id not in before]
    assert issued, "the test writer issued no token"
    assert {t.owner_id for t in issued} == {eid}


async def test_editor_case_results_never_show_a_limit_amount(app, kdb, upstream_mock, monkeypatch):
    """A test case refused for spending in a co-editor's build reads only the plain co-editor
    sentence, in the stored results and in what the builder is told."""
    from test_generate_build import CASES, GOOD_PROMPT, done, settle, write
    from test_generate_build import Upstream as BuildUpstream

    from zerolag.generate import build as build_mod
    from zerolag.generate.runner import CaseResult

    upstream = BuildUpstream(
        upstream_mock,
        _msg([write("prompt.md", GOOD_PROMPT), write("tests/cases.yaml", CASES)]),
        _msg([done()]),
    )
    refused = "The agent's model call failed: You've reached your daily spending limit of $5.00"

    async def fake(app_, payer, files, cases, on_case, on_started=None, **k):
        if on_started is not None:
            await on_started()
        out = [
            CaseResult(index=i, input="x", passed=False, failures=[refused])
            for i in range(len(cases))
        ]
        for r in out:
            await on_case(r)
        return out

    monkeypatch.setattr(build_mod, "run_cases", fake)
    owner, oid = await _login(app)
    pid = await _project(app, oid)
    editor, _eid = await _coedit(app, owner, pid)
    r = await editor.post(f"/api/projects/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    await settle()
    async with app.state.sessionmaker() as s:
        build = await s.scalar(select(Build).where(Build.project_id == pid))
    stored = json.dumps(build.cases)
    assert build.cases and "$5.00" not in stored
    assert COEDITOR_LIMIT_MESSAGE in stored
    told = json.dumps(upstream.builder_bodies)
    assert "Some test cases failed" in told and "$5.00" not in told
    for who in (owner, editor):
        assert "$5.00" not in json.dumps((await who.get(f"/api/projects/{pid}")).json())


async def test_owners_case_results_never_show_their_limit_to_an_editor(app, kdb):
    """The other way: a case in the owner's build refused for the owner's spending reads, to
    a co-editor, only the plain sentence that the owner's limit was reached."""
    from test_runtime_preview import _ready_project

    owner, oid = await _login(app)
    pid, bid = await _ready_project(app, oid, status="ready")
    editor, _eid = await _coedit(app, owner, pid)
    refused = "The agent's model call failed: You've reached your daily spending limit of $5.00"
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, bid)
        build.cases = [{"index": 0, "input": "x", "passed": False, "failures": [refused]}]
        build.checks = [refused]
        await s.commit()
    mine = json.dumps((await owner.get(f"/api/projects/{pid}")).json()["build"])
    assert "$5.00" in mine
    theirs = json.dumps((await editor.get(f"/api/projects/{pid}")).json()["build"])
    assert "$5.00" not in theirs and "x" in theirs
