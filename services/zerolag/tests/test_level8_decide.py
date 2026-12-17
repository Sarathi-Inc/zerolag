"""Level 8 plan 3, Task 6: an agent at Automatic releases a proven change itself; the always-ask
list still asks; three clean releases promote an agent with enough proof."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_case_runs import Judge
from test_improve_api import FIXED
from test_improve_run import GOOD, FakeRuns, _items, _key, _setup  # noqa: F401  (fixture)
from test_level8_watch import _agent as _released_agent
from test_level8_watch import _now, _released, _runs, _watches
from test_runtime_deploy import (
    agents,  # noqa: F401  (fixture)
    deploy_now,
    runtime,
    settle_all,
)
from test_runtime_preview import Upstream

from zerolag.assistant.runtime import seal
from zerolag.autonomy import decide, notices, watch
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.models import AgentAutonomy, Notice
from zerolag.builder.models import Project
from zerolag.feedback.models import FeedbackItem
from zerolag.improve import release as release_mod
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.models import Improvement
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange, AgentVersion

REAL_READY = decide.ready_to_release


@pytest.fixture(autouse=True)
def _runner_on_and_ready(monkeypatch):
    """Automatic release needs the background runner (DBOS) and enough proof on the card; the
    tests here give both unless they test their absence."""
    from zerolag.autonomy import loop

    monkeypatch.setattr(loop, "in_use", lambda app: True)
    monkeypatch.setattr(decide, "ready_to_release", lambda card: True)


OUTSIDE_RULE = {
    "ops": [{"op": "add", "text": "Always email the customer a receipt."}],
    "sentence": "Emails the customer a receipt.",
}


async def _proposal(
    app,
    monkeypatch,
    *,
    standing="automatic",
    trigger="fixes",
    rules=GOOD,
    callers=False,
    paused=False,
    deploy=None,
):
    """A built chat agent whose improvement (started by `trigger`) reaches review and is
    decided. `deploy` deploys v2 first (given the fixtures' client hook)."""
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr, judge=Judge(rules))
    if deploy is not None:
        await deploy(c, pid)
    async with app.state.sessionmaker() as s:
        row = await autonomy_store.ensure_row(s, pid, oid)
        row.standing, row.paused_after_rollbacks = standing, paused
        await s.commit()
    ids = await _items(
        app,
        pid,
        oid,
        fr.ids,
        [("b1", "b", "case_added", "Say sorry."), ("c1", "c", "case_added", None)],
    )
    if callers:
        async with app.state.sessionmaker() as s:
            item = await s.get(FeedbackItem, ids["c1"])
            item.source, item.agent_feedback_id = "caller", "f_c1"
            await s.commit()
    row = await improve_start.start(app, pid, trigger)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    return c, oid, pid, v2, row.id


async def _row(app, iid) -> Improvement:
    async with app.state.sessionmaker() as s:
        return await s.get(Improvement, iid)


async def _notices(app, pid) -> list[Notice]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Notice).where(Notice.project_id == pid).order_by(Notice.created_at)
            )
        )


async def _current(app, pid) -> int:
    async with app.state.sessionmaker() as s:
        return (await versions_store.current_version(s, pid)).number


async def _standing(app, pid) -> str:
    async with app.state.sessionmaker() as s:
        return (await s.get(AgentAutonomy, pid)).standing


async def _asked(app, monkeypatch, reason: str, **kw) -> list[Notice]:
    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch, **kw)
    await c.aclose()
    row = await _row(app, iid)
    stored = reason or "Agents at Suggest ask before every change."
    assert (row.status, row.released_by, row.ask_reason) == ("review", None, stored)
    assert await _current(app, pid) == v2.number
    assert await _standing(app, pid) == kw.get("standing", "automatic")  # unchanged
    found = await _notices(app, pid)
    needs = [n for n in found if n.kind == "needs_you"]
    assert len(needs) == 1
    assert needs[0].title == "Refund has a change waiting for you"
    assert needs[0].body == (reason or "Agents at Suggest ask before every change.")
    return found


async def test_automatic_agent_releases_a_passing_change(
    app,
    monkeypatch,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    Upstream(upstream_mock)

    async def deploy(c, pid):
        r, shown = await deploy_now(app, c, pid)
        assert r.status_code == 200 and shown["status"] == "running", shown

    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch, deploy=deploy)
    await settle_all(app)
    row = await _row(app, iid)
    assert (row.status, row.released_by, row.version_number) == ("approved", "agent", v2.number + 1)
    assert await _current(app, pid) == v2.number + 1
    assert (await runtime(app, pid)).deployed_build_id == row.candidate_build_id
    async with app.state.sessionmaker() as s:
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid, AgentChange.kind == "version")
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
    assert change.actor == "agent"
    # the release is watched like the owner's approval
    await watch.advance(app, pid, _now())
    w = (await _watches(app, pid))[-1]
    assert (w.version_number, w.kind, w.stage, w.improvement_id) == (
        v2.number + 1,
        "rules",
        "watching",
        iid,
    )
    (n,) = [x for x in await _notices(app, pid) if x.kind == "released"]
    assert n.title == f"Refund released v{v2.number + 1} by itself"
    assert n.body == (
        "It learned: Asks for the order number first. It passed every release check. Zerolag is "
        "watching it on real runs; undo it in Zerolag if you want."
    )
    emailed = notices._email_body(app.state.settings, n)
    assert "order number" not in emailed and emailed.startswith("It learned a new rule.")
    assert await _standing(app, pid) == "automatic"
    await c.aclose()


async def test_suggest_agent_leaves_it_for_the_owner(app, monkeypatch):
    await _asked(app, monkeypatch, None, standing="suggest")


async def test_always_ask_caller_feedback(app, monkeypatch):
    await _asked(app, monkeypatch, "It learned from your users' feedback, not yours.", callers=True)


async def test_always_ask_outside_action_rule(app, monkeypatch):
    await _asked(
        app,
        monkeypatch,
        "Its rules are about actions that reach outside or about approvals.",
        rules=OUTSIDE_RULE,
    )


async def test_always_ask_anchors_disagree(app, monkeypatch):
    async def disagree(*_a, **_k):
        return (0, 3)

    monkeypatch.setattr(improve_run, "anchor_agreement", disagree)
    found = await _asked(app, monkeypatch, "The scorer disagrees with your own ratings.")
    (check,) = [n for n in found if n.kind == "judge_check"]
    assert check.title == "Refund's scorer needs a look"


async def test_always_ask_when_paused(app, monkeypatch):
    await _asked(
        app,
        monkeypatch,
        "Improving by itself is paused, so it asks before every change.",
        paused=True,
    )


async def test_owner_action_wins_over_automatic_release(app, monkeypatch):
    real = release_mod.release
    clients: list = []

    async def owner_first(app_, improvement_id, actor, accept_warnings, **kw):
        # the owner reverts to v1 just as the agent is about to release
        (c,) = clients
        row = await _row(app, improvement_id)
        r = await c.post(f"/api/projects/{row.project_id}/changes/revert", json={"version": 1})
        assert r.status_code == 200, r.text
        return await real(app_, improvement_id, actor, accept_warnings, **kw)

    monkeypatch.setattr(release_mod, "release", owner_first)
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    clients.append(c)
    async with app.state.sessionmaker() as s:
        (await autonomy_store.ensure_row(s, pid, oid)).standing = "automatic"
        await s.commit()
    await _items(app, pid, oid, fr.ids, [("b1", "b", "case_added", "Say sorry.")])
    iid = (await improve_start.start(app, pid, "fixes")).id
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    row = await _row(app, iid)
    assert (row.status, row.released_by) == ("discarded", None)
    assert await _current(app, pid) == 1
    async with app.state.sessionmaker() as s:
        top = await s.scalar(
            select(func.max(AgentVersion.number)).where(AgentVersion.project_id == pid)
        )
    assert top == v2.number  # no version was made
    assert not [n for n in await _notices(app, pid) if n.kind == "released"]
    await c.aclose()


async def test_owner_started_improvement_never_auto_releases(app, monkeypatch):
    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch, trigger="owner")
    await c.aclose()
    row = await _row(app, iid)
    assert (row.status, row.ask_reason) == ("review", None)
    assert await _current(app, pid) == v2.number
    assert await _notices(app, pid) == []


# --- promotion --------------------------------------------------------------------------------


async def _clean_release(app, pools: dict, clean_before: int = 2):
    pid, owner, _b1, _b2 = await _released_agent(app)
    card = {
        "pools": {p: {"total": n} for p, n in pools.items()},
        "anchors": {"ready": True},
        "failed": [],
    }
    async with app.state.sessionmaker() as s:
        imp = await s.scalar(select(Improvement).where(Improvement.project_id == pid))
        imp.scorecard_ciphertext = seal(card, app.state.settings)
        row = await autonomy_store.ensure_row(s, pid, owner)
        row.clean_releases = clean_before
        await s.commit()
    released = _now() - timedelta(days=2)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 30, failed=1)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert w.outcome == "clean"
    return pid


async def test_three_clean_releases_promote_when_ready(app):
    pid = await _clean_release(app, {"core": 3, "hidden": 5, "learn": 4})
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
    assert (row.standing, row.clean_releases) == ("automatic", 3)
    (n,) = [x for x in await _notices(app, pid) if x.kind == "promoted"]
    async with app.state.sessionmaker() as s:
        name = (await s.get(Project, pid)).title
    assert n.title == f"{name} now releases its own improvements"
    assert n.body == (
        "It passed 3 releases in a row. It still asks about changes on the always-ask list, and "
        "goes back to asking after any rollback."
    )
    assert n.email_status == "none"


async def test_promotion_waits_for_enough_tests(app):
    pid = await _clean_release(app, {"core": 3, "hidden": 4, "learn": 4})
    async with app.state.sessionmaker() as s:
        row = await s.get(AgentAutonomy, pid)
    assert (row.standing, row.clean_releases) == ("suggest", 3)
    assert not [x for x in await _notices(app, pid) if x.kind == "promoted"]
    # two clean releases aren't enough, however ready
    pid = await _clean_release(app, {"core": 3, "hidden": 5}, clean_before=1)
    assert await _standing(app, pid) == "suggest"
    assert decide.OUTSIDE_WORDS[0] == "send"


# --- fix round 1 ------------------------------------------------------------------------------


async def test_a_refused_automatic_release_asks_the_owner(app, monkeypatch):
    real = release_mod.release

    async def deploying(app_, improvement_id, actor, accept_warnings, **kw):
        row = await _row(app, improvement_id)
        app_.state.deploys[row.project_id] = object()  # the owner is redeploying it
        try:
            return await real(app_, improvement_id, actor, accept_warnings, **kw)
        finally:
            app_.state.deploys.pop(row.project_id, None)

    monkeypatch.setattr(release_mod, "release", deploying)
    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch)
    await c.aclose()
    row = await _row(app, iid)
    assert (row.status, row.released_by) == ("review", None)
    assert row.ask_reason is not None
    assert row.ask_reason.startswith("It couldn't be released by itself: ")
    assert await _current(app, pid) == v2.number
    (n,) = [x for x in await _notices(app, pid) if x.kind == "needs_you"]
    assert n.body == row.ask_reason


async def test_demoted_between_decision_and_release_isnt_released(app, monkeypatch):
    real = release_mod.release

    async def demoted_first(app_, improvement_id, actor, accept_warnings, **kw):
        row = await _row(app, improvement_id)
        async with app.state.sessionmaker() as s:
            (await s.get(AgentAutonomy, row.project_id)).standing = "suggest"  # a rollback
            await s.commit()
        return await real(app_, improvement_id, actor, accept_warnings, **kw)

    monkeypatch.setattr(release_mod, "release", demoted_first)
    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch)
    await c.aclose()
    row = await _row(app, iid)
    assert (row.status, row.released_by) == ("review", None)
    assert row.ask_reason == (
        "It couldn't be released by itself: It no longer releases its own improvements."
    )
    assert await _current(app, pid) == v2.number
    assert [x.kind for x in await _notices(app, pid)] == ["needs_you"]


async def test_an_undecided_proposal_is_decided_on_the_next_tick(app, monkeypatch):
    from zerolag.autonomy import loop

    # a restart cut the decision off: the proposal is in review, never decided
    monkeypatch.setattr(improve_run, "_decide_later", lambda app_, iid: None)
    c, _oid, pid, v2, iid = await _proposal(app, monkeypatch)
    await c.aclose()
    improve_run._deciding_ids.clear()  # a new process: nothing is deciding it
    row = await _row(app, iid)
    assert (row.status, row.ask_reason) == ("review", None)
    assert await _notices(app, pid) == []

    monkeypatch.setattr(loop, "in_use", lambda app_: True)
    assert await loop.consider(app, pid, _now()) is None
    row = await _row(app, iid)
    assert (row.status, row.released_by) == ("approved", "agent")
    assert await _current(app, pid) == v2.number + 1
    assert [x.kind for x in await _notices(app, pid)] == ["released"]
    # an undecided proposal of an agent at Suggest is left for the owner, once
    monkeypatch.setattr(improve_run, "_decide_later", lambda app_, iid: None)
    c, _oid, pid, _v2, iid = await _proposal(app, monkeypatch, standing="suggest")
    await c.aclose()
    improve_run._deciding_ids.clear()
    await loop.consider(app, pid, _now())
    await loop.consider(app, pid, _now())
    assert (await _row(app, iid)).ask_reason == "Agents at Suggest ask before every change."
    assert [x.kind for x in await _notices(app, pid)] == ["needs_you"]


def _rules_row(old: str, new: str) -> Improvement:
    return Improvement(
        project_id="p", owner_id="o", base_version_id="none", old_rules=old, new_rules=new
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # a removed approval rule
        ("- Always ask the manager for approval before a refund.\n- Be kind.", "- Be kind."),
        # one edited away
        ("- Always ask the manager for approval first.", "- Handle every request yourself."),
        ("", "- Never paid out without checking."),
        ("", "- Tell them once the receipt is sent."),
        ("", "- Confirm by e-mail."),
        ("", "- Buy nothing over $50."),
        ("", "- It bought the ticket already."),
    ],
)
async def test_always_ask_screens_removed_and_irregular_rules(app, old, new):
    async with app.state.sessionmaker() as s:
        reason = await decide.ask_reason(s, _rules_row(old, new), None)
    assert reason == "Its rules are about actions that reach outside or about approvals."


async def test_always_ask_screen_lets_plain_rules_through(app):
    async with app.state.sessionmaker() as s:
        reason = await decide.ask_reason(
            s, _rules_row("- Be kind.", "- Be kind.\n- Ask for the order number."), None
        )
    assert reason is None


async def test_not_enough_proof_on_the_card_asks(app, monkeypatch):
    # the scorer couldn't be checked against 3 of the owner's ratings, or the tests shrank
    monkeypatch.setattr(decide, "ready_to_release", REAL_READY)
    await _asked(app, monkeypatch, decide.NOT_READY)
    assert decide.NOT_READY == (
        "It needs at least 3 of your own ratings checked, 3 core tests and 5 hidden tests "
        "before it releases its changes by itself."
    )


async def test_without_the_background_runner_it_asks(app, monkeypatch):
    from zerolag.autonomy import loop

    monkeypatch.setattr(loop, "in_use", lambda app: False)
    await _asked(app, monkeypatch, decide.NO_RUNNER)
    assert decide.NO_RUNNER == "Zerolag's background runner is off, so it asks before every change."


async def test_an_owner_retry_never_releases_by_itself(app, monkeypatch):
    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr, judge=Judge(GOOD))
    async with app.state.sessionmaker() as s:
        (await autonomy_store.ensure_row(s, pid, oid)).standing = "automatic"
        row = Improvement(
            project_id=pid,
            owner_id=oid,
            base_version_id=v2.id,
            status="failed",
            trigger="fixes",
            old_rules="",
            new_rules="- Ask for the order number.",
            error="The candidate didn't build.",
        )
        s.add(row)
        await s.commit()
        iid = row.id
    r = await c.post(f"/api/projects/{pid}/improvements/{iid}/retry", json={})
    assert r.status_code == 202, r.text
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    await c.aclose()
    row = await _row(app, iid)
    assert (row.status, row.trigger, row.released_by) == ("review", "owner", None)
    assert await _current(app, pid) == v2.number
    assert [x.kind for x in await _notices(app, pid)] == []


async def test_an_unexpected_error_leaves_it_for_the_owner(app, monkeypatch):
    async def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(release_mod, "release", broken)
    c, _oid, pid, _v2, iid = await _proposal(app, monkeypatch)
    await c.aclose()
    row = await _row(app, iid)
    assert (row.status, row.released_by, row.ask_reason) == ("review", None, decide.UNEXPECTED)
    (n,) = [x for x in await _notices(app, pid) if x.kind == "needs_you"]
    assert n.body == decide.UNEXPECTED
    async with app.state.sessionmaker() as s:
        assert await decide.undecided(s, pid) is None  # decided: not retried every tick


def test_ready_to_release_needs_three_ratings_checked_on_this_card():
    def card(judged):
        return {
            "pools": {"core": {"total": 3}, "hidden": {"total": 5}},
            "anchors": {"agreed": judged, "judged": judged, "ready": judged >= 3},
        }

    assert REAL_READY(card(3)) is True
    assert REAL_READY(card(2)) is False  # one rating's score couldn't be read
    assert REAL_READY(None) is False


async def test_rule_naming_member_is_outside_for_decide(app):
    """Level 9: a rule naming one of the employee's Can ask members reaches outside."""
    from test_handoffs_members import _employee as _member
    from test_handoffs_members import _user
    from test_handoffs_trace import rename

    from zerolag.handoffs import members

    async with app.state.sessionmaker() as s:
        owner = await _user(s)
        emp = await _member(s, owner, "Sales")
        desk = await _member(s, owner, "Desk")
        await rename(s, desk, "Research Desk")
        base = await versions_store.current_version(s, emp)
        await s.commit()
        row = Improvement(
            project_id=emp,
            owner_id=owner.id,
            base_version_id=base.id,
            old_rules="- Be kind.",
            new_rules="- Be kind.\n- Check the numbers with the research desk first.",
        )
        assert await decide.ask_reason(s, row, None) is None  # not on its list
        await members.set_can_ask(s, owner.id, emp, [desk])
        await s.flush()
        assert await decide.ask_reason(s, row, None) == decide.OUTSIDE
