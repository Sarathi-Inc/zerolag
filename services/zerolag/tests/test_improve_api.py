"""The owner's improvement API: start, latest, get, retry, approve and discard."""

import asyncio
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_commit_before_response import ProbeOnResponse
from test_generate_build import _login
from test_improve_run import GOOD, GOOD_RULES, FakeBuild, FakeRuns, _items, _old_stamp, _setup

from zerolag.accounts.models import User
from zerolag.builder.models import PrdVersion, Project
from zerolag.feedback.models import FeedbackItem
from zerolag.generate import build as build_mod
from zerolag.generate.models import Build
from zerolag.improve import run as improve_run
from zerolag.improve.models import Improvement
from zerolag.runtime import deploy
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import runs
from zerolag.versions.models import AgentVersion

FIXED = {"a": True, "b": False, "c": False}, {"a": True, "b": True, "c": True}
REGRESSED = (
    {"a": True, "b": False, "c": False},
    {"a": False, "b": True, "c": True},
    {"a": True},
    {"a": False},
)


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def _url(pid: str, rest: str = "") -> str:
    return f"/api/projects/{pid}/improvements{rest}"


async def _idle() -> None:
    await asyncio.wait_for(improve_run.wait_idle(), 30)


async def _reviewed(app, monkeypatch, tables=FIXED, items=True):
    """An improvement started through the API and finished in review."""
    fr = FakeRuns(*tables)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    ids = {}
    if items:
        ids = await _items(
            app, pid, oid, fr.ids,
            [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
        )  # fmt: skip
    r = await c.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    iid = r.json()["id"]
    assert r.json()["status"] == "running"
    await _idle()
    return c, oid, pid, v2, iid, ids, fr


async def test_start_then_review_then_approve_makes_the_next_version(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert got["status"] == "review"
    assert (got["attempt"], got["maxAttempts"], got["baseVersion"]) == (1, 3, v2.number)
    assert got["proposedVersion"] == v2.number + 1
    assert (got["livePassed"], got["candidatePassed"], got["regressions"]) == (1, 3, 0)
    assert (got["canApprove"], got["canRetry"]) == (True, False)
    assert got["newRules"] == GOOD_RULES and got["sentence"] == GOOD["sentence"]
    assert {"op": "+", "text": GOOD_RULES} in got["diff"]
    assert len(got["results"]) == 3 and got["error"] is None
    assert sorted(f["id"] for f in got["feedback"]) == sorted(ids.values())
    assert all(f["status"] == "proposed" for f in got["feedback"])

    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    changes = r.json()
    assert changes["current"] == v2.number + 1
    newest = changes["changes"][0]
    assert (newest["kind"], newest["summary"], newest["versionNumber"]) == (
        "version",
        GOOD["sentence"],
        v2.number + 1,
    )
    assert changes["versions"][0]["kind"] == "improve"

    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["status"], got["proposedVersion"], got["canApprove"]) == (
        "approved",
        v2.number + 1,
        False,
    )
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert row.approved_at is not None and row.version_number == v2.number + 1
        build = await s.get(Build, row.candidate_build_id)
        assert build.candidate is False
        items = list(await s.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(ids.values()))))
        assert {(i.status, i.version_number) for i in items} == {("live", v2.number + 1)}


async def test_approve_with_edited_sentence(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={"sentence": "x" * 201})
    assert r.status_code == 422
    r = await c.post(_url(pid, f"/{iid}/approve"), json={"sentence": "Checks the order first."})
    assert r.status_code == 200, r.text
    assert r.json()["changes"][0]["summary"] == "Checks the order first."
    assert r.json()["versions"][0]["summary"] == "Checks the order first."
    r = await c.post(_url(pid, f"/{iid}/approve"), json={"extra": 1})
    assert r.status_code == 422


async def test_approve_refused_with_regression(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["regressions"], got["canApprove"], got["canRetry"]) == (1, False, True)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={"acceptWarnings": True})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This proposal fails a check that can't be waived: it breaks tests that passed before.",
    )
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == v2.number


async def test_approve_without_gain_needs_accepting(app, monkeypatch):
    # Level 8: no gain is a gate warning the owner may accept, not a refusal
    same = ({"a": True, "b": False, "c": False}, {"a": True, "b": False, "c": False})
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, same)
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["status"], got["gateRule"], got["canApprove"]) == ("review", "gain", True)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This proposal has warnings: it doesn't fix a failing test. Approve again to accept them.",
    )


async def test_approve_refused_when_not_in_review(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    assert (await c.post(_url(pid, f"/{iid}/discard"), json={})).status_code == 200
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Only a proposal waiting for review can be approved.",
    )


async def test_approve_stale_closes_the_proposal(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    # the agent changed without closing the proposal (a revert or rebuild closes it itself)
    async with app.state.sessionmaker() as s:
        v1 = await s.scalar(
            select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == 1)
        )
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "The agent changed since this proposal was made. Start a new one.",
    )
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.discard_reason) == (
            "discarded",
            "The agent changed since this proposal was made.",
        )
        items = list(await s.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(ids.values()))))
        assert {(i.status, i.version_number, i.status_note) for i in items} == {
            ("case_added", None, "Proposal closed: The agent changed since this proposal was made.")
        }
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == 1


async def test_approve_refused_while_building(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    build_mod._running.add(pid)
    try:
        r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    finally:
        build_mod._running.discard(pid)
    assert (r.status_code, r.json()["detail"]) == (409, build_mod.BUILDING_MESSAGE)


async def test_approve_deploys_when_deployed(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        owner = (await s.get(Project, pid)).owner_id
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=owner,
                deployed_status="running",
                deployed_build_id=v2.build_id,
                slug="x",
            )
        )
        await s.commit()
        cand = (await s.get(Improvement, iid)).candidate_build_id
    calls: list[dict] = []

    async def fake_start(app_, project_id, rotate_key, rotate_secret=False, build_id=None):
        calls.append({"project": project_id, "build_id": build_id})
        async with app_.state.sessionmaker() as s:
            return await s.scalar(select(AgentRuntime)), None, None

    monkeypatch.setattr(deploy, "_start_deploy", fake_start)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    assert calls == [{"project": pid, "build_id": cand}]
    assert r.json()["current"] == v2.number + 1


async def test_discard_keeps_versions_unchanged(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    before = (await c.get(f"/api/projects/{pid}/changes")).json()
    r = await c.post(_url(pid, f"/{iid}/discard"), json={"reason": "x" * 301})
    assert r.status_code == 422
    r = await c.post(_url(pid, f"/{iid}/discard"), json={"reason": "Too strict."})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["canApprove"], r.json()["canRetry"]) == (
        "discarded",
        False,
        False,
    )
    assert (await c.get(f"/api/projects/{pid}/changes")).json() == before
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.discard_reason, row.finished_at is not None) == ("Too strict.", True)
        items = list(await s.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(ids.values()))))
        assert {(i.status, i.version_number, i.status_note) for i in items} == {
            ("case_added", None, "Proposal discarded: Too strict.")
        }
    r = await c.post(_url(pid, f"/{iid}/discard"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Only a proposal waiting for review or one that failed can be discarded.",
    )


async def test_retry_limits(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    for attempt in (2, 3):
        r = await c.post(_url(pid, f"/{iid}/retry"), json={})
        assert r.status_code == 202, r.text
        assert (r.json()["attempt"], r.json()["status"]) == (attempt, "running")
        await _idle()
        got = (await c.get(_url(pid, f"/{iid}"))).json()
        assert (got["status"], got["attempt"], got["regressions"]) == ("review", attempt, 1)
    assert got["canRetry"] is False
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This proposal has had its 3 tries. Discard it and start again.",
    )


async def test_retry_refused_without_regression_or_late_failure(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This proposal can't be tried again.")
    # a failure before the improver step: start a new improvement instead
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.status, row.error, row.new_rules = "failed", improve_run.NOTHING_TO_IMPROVE, None
        await s.commit()
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 409
    assert (await c.get(_url(pid, f"/{iid}"))).json()["canRetry"] is False
    # a candidate that didn't build is retryable
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.error, row.new_rules = "The candidate didn't build.", GOOD_RULES
        await s.commit()
    assert (await c.get(_url(pid, f"/{iid}"))).json()["canRetry"] is True
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 202, r.text
    await _idle()


async def test_start_refusals(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)

    # busy slot
    assert runs.reserve(pid)
    try:
        r = await c.post(_url(pid), json={})
    finally:
        runs.release(pid)
    assert (r.status_code, r.json()["detail"]) == (409, runs.BUSY)

    # building
    build_mod._running.add(pid)
    try:
        r = await c.post(_url(pid), json={})
    finally:
        build_mod._running.discard(pid)
    assert (r.status_code, r.json()["detail"]) == (409, build_mod.BUILDING_MESSAGE)

    # cap reached
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = Decimal(0)
        await s.commit()
    r = await c.post(_url(pid), json={})
    assert r.status_code == 429
    assert r.json()["detail"].startswith("You've reached your daily spending limit")
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = None
        await s.commit()

    # a proposal waiting for review
    async with app.state.sessionmaker() as s:
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="review"))
        await s.commit()
    r = await c.post(_url(pid), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Approve or discard the proposal that's waiting first.",
    )
    async with app.state.sessionmaker() as s:
        for row in await s.scalars(select(Improvement).where(Improvement.project_id == pid)):
            await s.delete(row)
        await s.commit()

    # no saved cases
    for case in (await c.get(f"/api/projects/{pid}/cases")).json()["cases"]:
        assert (await c.delete(f"/api/projects/{pid}/cases/{case['id']}")).status_code == 204
    r = await c.post(_url(pid), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Add saved test cases first: Improve needs them to measure the change.",
    )

    # a task agent
    async with app.state.sessionmaker() as s:
        prd = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        prd.data = {**prd.data, "template": "task"}
        await s.commit()
    r = await c.post(_url(pid), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Only chat and io agents and AI employees can learn from feedback for now.",
    )
    async with app.state.sessionmaker() as s:
        assert not list(await s.scalars(select(Improvement).where(Improvement.project_id == pid)))
    assert not runs.busy(pid)


async def test_start_refused_without_a_version(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, _oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = None
        await s.commit()
        for v in await s.scalars(select(AgentVersion).where(AgentVersion.project_id == pid)):
            await s.delete(v)
        await s.commit()
    r = await c.post(_url(pid), json={})
    assert (r.status_code, r.json()["detail"]) == (409, "Build the agent before improving it.")


async def test_other_owner_gets_404(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    other, _ = await _login(app)
    assert (await other.post(_url(pid), json={})).status_code == 404
    assert (await other.get(_url(pid, "/latest"))).status_code == 404
    assert (await other.get(_url(pid, f"/{iid}"))).status_code == 404
    for action in ("retry", "approve", "discard"):
        assert (await other.post(_url(pid, f"/{iid}/{action}"), json={})).status_code == 404
    assert (await c.get(_url(pid, f"/{iid}"))).json()["status"] == "review"


async def test_latest_suggests_at_three_waiting_fixes(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    r = await c.get(_url(pid, "/latest"))
    assert r.json() == {"improvement": None, "waitingFixes": 0, "suggest": False}
    spec = [("a1", "a", "case_added", None), ("b1", "b", "case_added", None)]
    await _items(app, pid, oid, fr.ids, spec)
    assert (await c.get(_url(pid, "/latest"))).json()["suggest"] is False
    await _items(app, pid, oid, fr.ids, [("c1", "c", "case_added", None)])
    got = (await c.get(_url(pid, "/latest"))).json()
    assert (got["waitingFixes"], got["suggest"]) == (3, True)

    # a stale running row (no run owns it) reads failed and stops blocking the suggestion
    async with app.state.sessionmaker() as s:
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="running"))
        await s.commit()
    got = (await c.get(_url(pid, "/latest"))).json()
    assert (got["improvement"]["status"], got["improvement"]["error"]) == (
        "failed",
        improve_run.INTERRUPTED,
    )
    assert got["suggest"] is True

    async with app.state.sessionmaker() as s:
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="review"))
        await s.commit()
    got = (await c.get(_url(pid, "/latest"))).json()
    assert (got["improvement"]["status"], got["suggest"]) == ("review", False)


async def test_unreadable_results_are_a_sentence(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        (await s.get(Improvement, iid)).results_ciphertext = "garbage"
        await s.commit()
    r = await c.get(_url(pid, f"/{iid}"))
    assert r.status_code == 200
    assert r.json()["results"] == [] and isinstance(r.json()["error"], str)


async def test_writes_committed_before_response(app, monkeypatch):
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    probed = ProbeOnResponse(app)
    raw = httpx.AsyncClient(transport=httpx.ASGITransport(app=probed), base_url="http://test")
    raw.cookies.update(dict(c.cookies))

    async def status(_body: bytes) -> str:
        async with app.state.sessionmaker() as s:
            return (await s.get(Improvement, iid)).status

    path = _url(pid, f"/{iid}/approve")
    probed.arm("POST", path, status)
    assert (await raw.post(path, json={})).status_code == 200
    assert probed.result == "approved"

    # a second improvement, discarded
    async with app.state.sessionmaker() as s:
        s.add(
            row := Improvement(
                project_id=pid,
                owner_id=_oid,
                base_version_id=(await s.scalar(
                    select(AgentVersion).where(AgentVersion.project_id == pid)
                    .order_by(AgentVersion.number.desc()).limit(1)
                )).id,
                status="failed",
            )
        )  # fmt: skip
        await s.commit()
        iid = row.id
    path = _url(pid, f"/{iid}/discard")
    probed.arm("POST", path, status)
    assert (await raw.post(path, json={})).status_code == 200
    assert probed.result == "discarded"

    # a start: the row exists by the time the response goes out (from the approved candidate,
    # which carries a package as a real one does: FakeBuild copies the base build's)

    async def started(body: bytes) -> str | None:
        import json

        async with app.state.sessionmaker() as s:
            row = await s.get(Improvement, json.loads(body)["id"])
            return row.status if row else None

    probed.arm("POST", _url(pid), started)
    r = await raw.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    assert probed.result in ("running", "review", "failed")
    await _idle()
    await raw.aclose()


async def test_fake_build_used(app, monkeypatch):
    """Guard: the candidate build in these tests is the fake one (no real build runs)."""
    fr = FakeRuns(*FIXED)
    fb = FakeBuild()
    c, _oid, pid, _v2, used, _judge = await _setup(app, monkeypatch, fr, fb)
    assert used is fb
    assert (await c.post(_url(pid), json={})).status_code == 202
    await _idle()
    assert len(fb.calls) == 1


class FilesBuild(FakeBuild):
    """A candidate that carries a source build's files, its tests/cases.yaml among them (every
    FakeBuild does now: the base build's files with the given slots)."""


async def test_approve_keeps_build_cases_the_owner_removed_out(app, monkeypatch):
    fr, fb = FakeRuns(*FIXED), FilesBuild()
    c, _oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr, fb)
    fb.source = v2.build_id
    # _setup removed the build's own cases from the saved set and kept three owner cases
    before = sorted(x["id"] for x in (await c.get(f"/api/projects/{pid}/cases")).json()["cases"])
    assert len(before) == 3
    r = await c.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    iid = r.json()["id"]
    await _idle()
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    after = sorted(x["id"] for x in (await c.get(f"/api/projects/{pid}/cases")).json()["cases"])
    assert after == before


async def test_start_refused_on_an_older_template(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, _oid, pid, v2, fb, _judge = await _setup(app, monkeypatch, fr)
    await _old_stamp(app, v2.build_id)
    r = await c.post(_url(pid), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Rebuild the agent on the latest template first, then improve it.",
    )
    async with app.state.sessionmaker() as s:
        assert not list(await s.scalars(select(Improvement).where(Improvement.project_id == pid)))
    assert not runs.busy(pid) and fb.calls == []


async def test_retry_refused_while_another_proposal_waits(app, monkeypatch):
    c, oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.status, row.error = "failed", "The candidate didn't build."
        s.add(Improvement(project_id=pid, owner_id=oid, base_version_id=v2.id, status="review"))
        await s.commit()
    assert (await c.get(_url(pid, f"/{iid}"))).json()["canRetry"] is True
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Approve or discard the proposal that's waiting first.",
    )
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).attempt == 1
    assert not runs.busy(pid)


async def test_review_header_has_the_next_number_without_feedback(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch, items=False)
    assert ids == {}
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["status"], got["feedback"]) == ("review", [])
    assert got["proposedVersion"] == v2.number + 1


async def test_retry_refused_on_an_older_template(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    assert (await c.get(_url(pid, f"/{iid}"))).json()["canRetry"] is True
    await _old_stamp(app, v2.build_id)  # the template moved on since the first attempt
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Rebuild the agent on the latest template first, then improve it.",
    )
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).attempt == 1
    assert not runs.busy(pid)


async def test_approve_with_unreadable_scorecard_refuses_plainly(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert row.gate_passed is not None
        row.scorecard_ciphertext = "garbage"
        await s.commit()
    sentence = "This proposal's scorecard can't be read. Discard it and improve again."
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert got["canApprove"] is False
    for body in ({}, {"acceptWarnings": True}):
        r = await c.post(_url(pid, f"/{iid}/approve"), json=body)
        assert (r.status_code, r.json()["detail"]) == (409, sentence)
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == v2.number
    r = await c.post(_url(pid, f"/{iid}/discard"), json={})
    assert r.status_code == 200
