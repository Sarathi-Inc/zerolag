"""Feedback statuses through an improvement (proposed → live → reverted), stale proposals
closing on a rebuild or a revert, and the improvement details in the Changes list."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_improve_api import FIXED, REGRESSED, _idle, _reviewed, _url
from test_improve_run import GOOD_RULES, FakeBuild, FakeRuns, _items, _setup, _start
from test_versions import _finish_build, _new_build

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.models import Build
from zerolag.improve import routes as improve_routes
from zerolag.improve import run as improve_run
from zerolag.improve import store as improve_store
from zerolag.improve.models import Improvement
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions.models import AgentChange, AgentVersion

REBUILT = "The agent was rebuilt."
REVERTED = "The agent was reverted."


async def _rows(app, ids) -> list[FeedbackItem]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(FeedbackItem).where(FeedbackItem.id.in_(list(ids)))))


async def _inbox(c, pid) -> dict[str, dict]:
    r = await c.get(f"/api/projects/{pid}/feedback")
    assert r.status_code == 200, r.text
    return {i["id"]: i for i in r.json()["items"]}


async def _make_caller(app, item_id: str) -> None:
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, item_id)
        item.source, item.agent_feedback_id = "caller", f"fb_{item_id}"
        item.pushed_status = item.status
        await s.commit()


async def _deployed(app, pid, build_id) -> None:
    async with app.state.sessionmaker() as s:
        owner = (await s.get(Project, pid)).owner_id
        s.add(
            AgentRuntime(
                project_id=pid,
                owner_id=owner,
                deployed_status="running",
                deployed_build_id=build_id,
                slug="x",
            )
        )
        await s.commit()


def test_status_text():
    item = FeedbackItem(status="proposed", version_number=6)
    assert fb_store.status_text(item) == "In v6 (proposed)"
    item.status = "live"
    assert fb_store.status_text(item) == "Live in v6"
    item.status = "reverted"
    assert fb_store.status_text(item) == "Reverted in v6"
    item.status, item.version_number = "case_added", None
    assert fb_store.status_text(item) == "Turned into a test case"
    item.status = "live"
    assert fb_store.status_text(item) == "Live"


async def test_review_moves_items_to_proposed_then_live(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    ids = await _items(
        app, pid, oid, fr.ids,
        [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
    )  # fmt: skip
    await _make_caller(app, ids["b1"])
    assert (await c.post(_url(pid), json={})).status_code == 202
    await _idle()
    n = v2.number + 1
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"In v{n} (proposed)"}
    (caller,) = [i for i in await _rows(app, [ids["b1"]])]
    assert caller.status == "proposed" and fb_store.is_pending(caller)

    # the push sends the status with its text as the note
    sent: list[dict] = []

    async def fake_call(_app, _container, _key, method, path, body):
        sent.append({"method": method, "path": path, "body": body})
        return httpx.Response(204)

    monkeypatch.setattr(fb_store.agents, "call_agent", fake_call)
    src = SimpleNamespace(container="c", key="k")
    assert await fb_store.push_item(app, src, ids["b1"])
    assert sent[-1]["body"] == {"status": "proposed", "note": f"In v{n} (proposed)"}

    latest = (await c.get(_url(pid, "/latest"))).json()["improvement"]
    assert (await c.post(_url(pid, f"/{latest['id']}/approve"), json={})).status_code == 200
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"Live in v{n}"}
    (caller,) = await _rows(app, [ids["b1"]])
    assert caller.status == "live" and fb_store.is_pending(caller)
    assert await fb_store.push_item(app, src, ids["b1"])
    assert sent[-1]["body"] == {"status": "live", "note": f"Live in v{n}"}


async def test_discard_returns_items_with_reason(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(_url(pid, f"/{iid}/discard"), json={"reason": "too strict"})
    assert r.status_code == 200, r.text
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number, i.status_note) for i in items} == {
        ("case_added", None, "Proposal discarded: too strict")
    }


async def test_return_to_inbox_leaves_items_that_left_proposed(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        fb_store.set_status(await s.get(FeedbackItem, ids["b1"]), "dismissed", "No.")
        await s.commit()
    assert (await c.post(_url(pid, f"/{iid}/discard"), json={})).status_code == 200
    got = {i.id: i for i in await _rows(app, ids.values())}
    assert (got[ids["b1"]].status, got[ids["b1"]].status_note) == ("dismissed", "No.")
    assert (got[ids["c1"]].status, got[ids["c1"]].status_note) == (
        "case_added",
        "Proposal discarded.",
    )


async def test_revert_marks_undone_items_reverted(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    assert (await c.post(_url(pid, f"/{iid}/approve"), json={})).status_code == 200
    n = v2.number + 1
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": v2.number})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == v2.number
    assert r.json()["changes"][0]["summary"] == f"Reverted to v{v2.number}."
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number) for i in items} == {("reverted", n)}
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"Reverted in v{n}"}


async def test_revert_keeps_items_of_versions_still_in_place(app, monkeypatch):
    c, oid, pid, v2, iid, _ids, fr = await _reviewed(app, monkeypatch)
    assert (await c.post(_url(pid, f"/{iid}/approve"), json={})).status_code == 200
    older = await _items(app, pid, oid, fr.ids, [("a1", "a", "case_added", None)])
    async with app.state.sessionmaker() as s:
        item = await s.get(FeedbackItem, older["a1"])
        fb_store.set_status(item, "live")
        item.version_number = v2.number
        await s.commit()
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": v2.number})
    assert r.status_code == 200, r.text
    (kept,) = await _rows(app, older.values())
    assert (kept.status, kept.version_number) == ("live", v2.number)


async def test_rebuild_closes_a_waiting_proposal(app, monkeypatch):
    c, oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    bid = await _new_build(app, pid, oid, 1)
    await _finish_build(app, pid, bid, "ready")
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.discard_reason) == ("discarded", REBUILT)
        assert row.finished_at is not None
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number, i.status_note) for i in items} == {
        ("case_added", None, f"Proposal closed: {REBUILT}")
    }
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 409


async def test_a_candidate_build_closes_nothing(app, monkeypatch):
    _c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    bid = await _new_build(app, pid, oid, 1)
    async with app.state.sessionmaker() as s:
        (await s.get(Build, bid)).candidate = True
        await s.commit()
    from zerolag.generate.build import _finish

    await _finish(app, pid, bid, None, "ready", None, candidate=True)
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, iid)).status == "review"


async def test_revert_closes_a_waiting_proposal_and_approve_is_refused(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.discard_reason) == ("discarded", REVERTED)
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number, i.status_note) for i in items} == {
        ("case_added", None, f"Proposal closed: {REVERTED}")
    }
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Only a proposal waiting for review can be approved.",
    )
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == 1


async def test_close_stale_cancels_a_running_improvement(app, monkeypatch):
    gate = asyncio.Event()  # never set: the run hangs on the live tests until cancelled
    fr = FakeRuns(*FIXED, gate=gate)
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    iid = await _start(app, pid, oid, v2)
    for _ in range(100):
        if fr.calls:
            break
        await asyncio.sleep(0.01)
    assert fr.calls
    async with app.state.sessionmaker() as s:
        await s.refresh(await s.get(Project, pid), with_for_update=True)  # as revert holds it
        await asyncio.wait_for(improve_store.close_stale(s, pid, REVERTED), 10)
        await s.commit()
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.error) == ("failed", improve_run.INTERRUPTED)
    assert not improve_run._tasks


async def test_trim_keeps_proposed_live_and_reverted(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    _c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    ids = await _items(
        app, pid, oid, fr.ids,
        [
            ("p", "a", "proposed", None),
            ("l", "b", "live", None),
            ("r", "c", "reverted", None),
            ("d", "a", "dismissed", None),
        ],
    )  # fmt: skip
    monkeypatch.setattr(fb_store, "MAX_ITEMS", 4)
    async with app.state.sessionmaker() as s:
        assert await fb_store.make_room(s, pid) is True
        await s.commit()
    async with app.state.sessionmaker() as s:
        assert await fb_store.make_room(s, pid) is True  # 3 left: one more fits
        monkeypatch.setattr(fb_store, "MAX_ITEMS", 3)
        assert await fb_store.make_room(s, pid) is False
        await s.commit()
    left = {i.id for i in await _rows(app, ids.values())}
    assert left == {ids["p"], ids["l"], ids["r"]}


async def test_changes_entry_shows_improvement_details(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    top = r.json()["versions"][0]
    assert top["kind"] == "improve" and top["number"] == v2.number + 1
    imp = top["improvement"]
    assert imp["id"] == iid and imp["feedbackCount"] == len(ids)
    assert (imp["livePassed"], imp["liveTotal"]) == (1, 3)
    assert (imp["candidatePassed"], imp["candidateTotal"]) == (3, 3)
    assert imp["approvedAt"] is not None and imp["trigger"] == "owner"
    assert {"op": "+", "text": GOOD_RULES} in imp["diff"]
    assert all("improvement" not in v for v in r.json()["versions"][1:])
    got = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert got["versions"][0]["improvement"] == imp


async def test_approve_blocked_sentences(app, monkeypatch):
    """A Level 7 proposal (made before the release gate) keeps its two refusals."""
    c, _oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.gate_passed, row.gate_rule, row.scorecard_ciphertext = None, None, None
        await s.commit()
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["canApprove"], got["approveBlocked"]) == (False, improve_routes.HAS_REGRESSIONS)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.regressions, row.candidate_passed, row.live_passed = 0, 1, 1
        await s.commit()
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["canApprove"], got["approveBlocked"]) == (False, improve_routes.NO_GAIN)
    async with app.state.sessionmaker() as s:
        (await s.get(Improvement, iid)).candidate_passed = 3
        await s.commit()
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["canApprove"], got["approveBlocked"]) == (True, None)


async def test_approve_without_a_candidate_closes_the_proposal(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        (await s.get(Build, row.candidate_build_id)).status = "build_failed"
        await s.commit()
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert (got["canApprove"], got["approveBlocked"]) == (False, improve_routes.NO_CANDIDATE)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, improve_routes.NO_CANDIDATE)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.discard_reason) == ("discarded", improve_routes.NO_CANDIDATE)
    items = await _rows(app, ids.values())
    assert {(i.status, i.status_note) for i in items} == {
        ("case_added", f"Proposal closed: {improve_routes.NO_CANDIDATE}")
    }
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == v2.number


async def test_approve_stops_the_preview_before_deploying(app, monkeypatch):
    c, _oid, pid, v2, iid, _ids, _fr = await _reviewed(app, monkeypatch)
    await _deployed(app, pid, v2.build_id)
    order: list[str] = []

    async def fake_stop(_app, project_id, expected=None):
        order.append("stop")

    async def fake_start(app_, project_id, rotate_key, rotate_secret=False, build_id=None):
        order.append("deploy")
        raise RuntimeUnavailable("The agent runtime isn't available right now.")

    monkeypatch.setattr(preview, "stop_preview", fake_stop)
    monkeypatch.setattr(deploy, "_start_deploy", fake_start)
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 503
    assert order == ["stop", "deploy"]
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == v2.number + 1


async def test_retry_refused_at_the_cap(app, monkeypatch):
    c, oid, pid, _v2, iid, _ids, _fr = await _reviewed(app, monkeypatch, REGRESSED)
    async with app.state.sessionmaker() as s:
        (await s.get(User, oid)).daily_cap_usd = Decimal(0)
        await s.commit()
    r = await c.post(_url(pid, f"/{iid}/retry"), json={})
    assert r.status_code == 429
    assert r.json()["detail"].startswith("You've reached your daily spending limit")
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert (row.status, row.attempt) == ("review", 1)


async def test_revert_pins_and_reverts_even_when_the_deploy_fails(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    assert (await c.post(_url(pid, f"/{iid}/approve"), json={})).status_code == 200
    await _deployed(app, pid, v2.build_id)

    async def fake_start(app_, project_id, rotate_key, rotate_secret=False, build_id=None):
        raise RuntimeUnavailable("The agent runtime isn't available right now.")

    monkeypatch.setattr(deploy, "_start_deploy", fake_start)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": v2.number})
    assert r.status_code == 503
    body = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert body["current"] == v2.number
    assert body["changes"][0]["summary"] == f"Reverted to v{v2.number}."
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number) for i in items} == {("reverted", v2.number + 1)}


async def test_acceptance_three_cases_to_live_and_back(app, monkeypatch):
    """Spec §10 plan 3: three accepted feedback cases failing on the live version → improve →
    the candidate passes all with no regressions → approve → live and listed → revert."""
    fr = FakeRuns({"a": False, "b": False, "c": False}, {"a": True, "b": True, "c": True})
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr, FakeBuild())
    ids = await _items(
        app, pid, oid, fr.ids,
        [
            ("a1", "a", "case_added", "Ask for the order number."),
            ("b1", "b", "case_added", "Say sorry first."),
            ("c1", "c", "case_added", "Don't give legal advice."),
        ],
    )  # fmt: skip
    latest = (await c.get(_url(pid, "/latest"))).json()
    assert (latest["waitingFixes"], latest["suggest"]) == (3, True)
    r = await c.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    iid = r.json()["id"]
    await _idle()
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert got["status"] == "review"
    assert (got["livePassed"], got["candidatePassed"], got["candidateTotal"]) == (0, 3, 3)
    assert (got["regressions"], got["canApprove"]) == (0, True)
    n = v2.number + 1

    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    changes = r.json()
    assert changes["current"] == n
    top = changes["versions"][0]
    assert (top["number"], top["kind"], top["improvement"]["feedbackCount"]) == (n, "improve", 3)
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"Live in v{n}"}

    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": v2.number})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == v2.number
    assert r.json()["changes"][0]["summary"] == f"Reverted to v{v2.number}."
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"Reverted in v{n}"}
    async with app.state.sessionmaker() as s:
        assert (
            await s.scalar(
                select(AgentVersion).where(AgentVersion.project_id == pid, AgentVersion.number == n)
            )
        ) is not None


async def test_reverting_forward_brings_items_back_live(app, monkeypatch):
    c, _oid, pid, v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    await _make_caller(app, ids["b1"])
    assert (await c.post(_url(pid, f"/{iid}/approve"), json={})).status_code == 200
    n = v2.number + 1
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": v2.number})
    assert r.status_code == 200, r.text
    assert {inbox["statusText"] for inbox in (await _inbox(c, pid)).values()} == {
        f"Reverted in v{n}"
    }
    pushed: list[str] = []

    async def fake_write_back(_app, item_id):
        pushed.append(item_id)

    monkeypatch.setattr(fb_store, "write_back", fake_write_back)
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": n})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == n
    items = await _rows(app, ids.values())
    assert {(i.status, i.version_number) for i in items} == {("live", n)}
    inbox = await _inbox(c, pid)
    assert {inbox[i]["statusText"] for i in ids.values()} == {f"Live in v{n}"}
    assert set(pushed) >= set(ids.values())


async def test_feedback_count_counts_only_items_made_live(app, monkeypatch):
    c, _oid, pid, _v2, iid, ids, _fr = await _reviewed(app, monkeypatch)
    async with app.state.sessionmaker() as s:  # left `proposed` before the approval
        fb_store.set_status(await s.get(FeedbackItem, ids["b1"]), "dismissed", "No.")
        await s.commit()
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["versions"][0]["improvement"]["feedbackCount"] == 1
    got = (await c.get(f"/api/projects/{pid}/changes")).json()
    assert got["versions"][0]["improvement"]["feedbackCount"] == 1


async def test_a_running_candidate_refuses_others_with_its_own_sentence(app, monkeypatch):
    from zerolag.generate import build as build_mod

    fr = FakeRuns(*FIXED)
    c, _oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    seen: dict[str, httpx.Response] = {}

    async def fake_run_build(app_, project_id, build_id, slots=None, candidate=False):
        assert candidate is True
        seen["revert"] = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
        seen["rebuild"] = await c.post(f"/api/projects/{pid}/rebuild", json={})
        seen["template"] = await c.post(f"/api/projects/{pid}/rebuild-template", json={})

    monkeypatch.setattr(build_mod, "run_build", fake_run_build)
    await build_mod.build_candidate(app, pid, 1, {})
    sentence = "An improvement is being tested for this agent. Wait for it to finish or discard it."
    for name, r in seen.items():
        assert (name, r.status_code, r.json()["detail"]) == (name, 409, sentence)
    assert not build_mod.build_running(pid)
    assert build_mod.busy_message(pid) == build_mod.BUILDING_MESSAGE
    assert (await c.get(f"/api/projects/{pid}/changes")).json()["current"] == v2.number


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest.fixture(autouse=True)
async def _no_tasks_left():
    yield
    await asyncio.wait_for(improve_run.wait_idle(), 30)


async def test_revert_follows_each_versions_lineage(app, monkeypatch):
    """v3 and v4 in a line on v2, a revert to v2, then v5 on v2: each revert makes live the
    items of the target and the versions it was built on, and only those."""
    fr = FakeRuns(*FIXED)
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    t = datetime.now(UTC) + timedelta(minutes=1)
    history = [("version", v2.number + 1), ("version", v2.number + 2), ("revert", v2.number)]
    history.append(("version", v2.number + 3))
    v3, v4, v5 = v2.number + 1, v2.number + 2, v2.number + 3
    async with app.state.sessionmaker() as s:
        for i, (kind, n) in enumerate(history):
            s.add(
                AgentChange(
                    project_id=pid, owner_id=oid, kind=kind, version_number=n, summary="x",
                    created_at=t + timedelta(seconds=i),
                )
            )  # fmt: skip
        ids = {}
        for n, status in ((v3, "reverted"), (v4, "reverted"), (v5, "live")):
            item = FeedbackItem(
                project_id=pid, owner_id=oid, source="owner", run_id=f"run_{n}", rating="down",
                content_ciphertext="x", status=status, version_number=n,
            )  # fmt: skip
            s.add(item)
            await s.flush()
            ids[n] = item.id
        await s.commit()

    async def revert_to(target: int) -> dict[int, str]:
        async with app.state.sessionmaker() as s:
            assert await improve_store.lineage(s, pid, target) >= {target, v2.number}
            await improve_store.mark_reverted(s, pid, target)
            await s.commit()
        got = {i.id: i.status for i in await _rows(app, ids.values())}
        return {n: got[i] for n, i in ids.items()}

    assert await revert_to(v4) == {v3: "live", v4: "live", v5: "reverted"}
    assert await revert_to(v3) == {v3: "live", v4: "reverted", v5: "reverted"}
    assert await revert_to(v5) == {v3: "reverted", v4: "reverted", v5: "live"}
    assert await revert_to(v2.number) == {v3: "reverted", v4: "reverted", v5: "reverted"}


async def test_improved_from_feedback_copy_carries_no_feedback_cases(app, kdb, monkeypatch):
    """Level 10 plan 2c: a copy takes only the saved cases whose source is "build". Those come
    only from a build's own tests/cases.yaml, which the generator writes from the plan; an
    improvement's candidate changes prompt.md alone and its release copies no cases. So an
    agent improved from feedback hands a copy none of the feedback-derived cases."""
    from zerolag.builder.models import PrdVersion
    from zerolag.generate.models import BuildFile
    from zerolag.sharing import copy as copy_mod
    from zerolag.versions import cases as saved
    from zerolag.versions.models import SavedCase

    fr = FakeRuns({"a": False, "b": False, "c": False}, {"a": True, "b": True, "c": True})
    fb = FakeBuild()
    c, oid, pid, _v2, _fb, _judge = await _setup(app, monkeypatch, fr, fb)
    async with app.state.sessionmaker() as s:  # the cases came from feedback (real runs)
        for row in await s.scalars(select(SavedCase).where(SavedCase.project_id == pid)):
            row.source = "feedback"
        private = {"example": 0, "input": "PRIV-fb a real caller's words", "checks": []}
        await saved.add_case(s, app.state.settings, pid, oid, "feedback", private)
        base_cases = await s.scalar(
            select(BuildFile.content).where(
                BuildFile.build_id == fb.source, BuildFile.path == "tests/cases.yaml"
            )
        )
        # and the base build's own cases are saved as "build", as after any build
        assert await saved.copy_build_cases(s, app.state.settings, await s.get(Build, fb.source))
        for plan in await s.scalars(select(PrdVersion).where(PrdVersion.project_id == pid)):
            plan.approved_at = datetime.now(UTC)
        await s.commit()
    async with app.state.sessionmaker() as s:
        from_feedback = {
            r.case_hash
            for r in await s.scalars(
                select(SavedCase).where(SavedCase.project_id == pid, SavedCase.source == "feedback")
            )
        }
        before = {
            r.case_hash
            for r in await s.scalars(
                select(SavedCase).where(SavedCase.project_id == pid, SavedCase.source == "build")
            )
        }
    await _items(
        app, pid, oid, fr.ids,
        [
            ("a1", "a", "case_added", "Ask for the order number."),
            ("b1", "b", "case_added", "Say sorry first."),
            ("c1", "c", "case_added", "Don't give legal advice."),
        ],
    )  # fmt: skip
    r = await c.post(_url(pid), json={})
    assert r.status_code == 202, r.text
    iid = r.json()["id"]
    await _idle()
    r = await c.post(_url(pid, f"/{iid}/approve"), json={})
    assert r.status_code == 200, r.text
    # the candidate kept the base build's own test cases: only prompt.md changed
    ((_v, slots),) = fb.calls
    assert slots.get("tests/cases.yaml") == base_cases
    async with app.state.sessionmaker() as s:
        builds = await s.scalars(
            select(SavedCase).where(SavedCase.project_id == pid, SavedCase.source == "build")
        )
        after = {r.case_hash for r in builds}
    assert after == before  # the release added no "build" cases

    async def no_build(*_a, **_k):
        return None

    monkeypatch.setattr(copy_mod, "start_build", no_build)
    r = await c.post(f"/api/agents/{pid}/copy", json={})
    assert r.status_code == 201, r.text
    async with app.state.sessionmaker() as s:
        rows = list(
            await s.scalars(select(SavedCase).where(SavedCase.project_id == r.json()["id"]))
        )
        texts = [str(saved.open_case(row, app.state.settings)) for row in rows]
    assert {row.source for row in rows} == {"build"}
    assert {row.case_hash for row in rows} == before
    assert not from_feedback & {row.case_hash for row in rows}
    assert not any("PRIV-fb" in t for t in texts)
