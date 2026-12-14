"""Level 8: one release gate decides every proposal and builds its scorecard."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_improve_run import FakeRuns, _done, _results, _setup, _start

from zerolag.assistant.runtime import unseal
from zerolag.improve import gate as gate_mod
from zerolag.improve import run as improve_run
from zerolag.improve.gate import (
    BLOCKING_FOR_OWNER,
    MAX_TOTAL_RATIO,
    RULE_TEXT,
    RULES,
    GateInputs,
    evaluate_gate,
    ready_for_automatic,
)
from zerolag.improve.models import Improvement

ADD = {"op": "add", "text": "Ask for the order number."}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def entry(pool="learn", live=True, cand=True, regression=False, **over):
    e = {
        "caseId": f"c{id(over)}",
        "input": "hi",
        "live": live,
        "candidate": cand,
        "regression": regression,
        "failures": [],
        "pool": pool,
        "liveScore": 4,
        "candidateScore": 4,
        "liveCost": 0.01,
        "candidateCost": 0.01,
        "liveSeconds": 2.0,
        "candidateSeconds": 2.0,
    }
    e.update(over)
    return e


def inputs(entries=None, **over):
    base = {
        "entries": entries if entries is not None else [entry(live=False), entry()],
        "ops": [ADD],
        "rules_chars": 30,
        "anchors": (9, 10),
        "same_reach": True,
        "rule_problem": None,
    }
    base.update(over)
    return GateInputs(**base)


def test_rule_order_and_blocking_rules():
    assert RULES == (
        "core", "core_live", "gain", "regression", "quality", "anchors", "cost_time", "reach",
        "size", "clean",
    )  # fmt: skip
    assert BLOCKING_FOR_OWNER == ("core", "regression", "reach", "clean")


def test_gate_passes_a_clean_fix():
    r = evaluate_gate(inputs())
    assert r.passed and r.failed_rule is None and r.warnings == []
    card = r.scorecard
    assert card["pools"]["learn"] == {"passed": 2, "total": 2, "fixed": 1, "broken": 0}
    assert card["pools"]["hidden"] == {"passed": 0, "total": 0, "fixed": 0, "broken": 0}
    assert card["score"] == {"live": 4, "candidate": 4}
    assert card["anchors"] == {"agreed": 9, "judged": 10, "ready": True}
    assert card["rules"] == {"ops": 1, "chars": 30}
    assert card["failedRule"] is None


def test_core_flaky_fails_first():
    core = entry("core", coreRuns=[True, True, False], cand=False)
    r = evaluate_gate(inputs([entry(live=False), core], ops=[ADD] * 4))
    assert r.failed_rule == "core" and not r.passed
    assert r.scorecard["failed"] == ["core", "size"] and r.warnings == ["size"]
    assert r.scorecard["pools"]["core"]["broken"] == 1


def test_core_fails_when_live_passes_and_candidate_fails():
    core = entry("core", live=True, cand=False, coreRuns=[False, False, False])
    r = evaluate_gate(inputs([entry(live=False), core]))
    assert (r.passed, r.failed_rule, r.warnings) == (False, "core", [])
    assert r.scorecard["core"]["failingLive"] == 0


def test_core_failing_on_live_too_is_only_a_warning():
    """A core case the live version fails as well isn't something the candidate broke: it
    doesn't block the owner, it is counted and shown as a warning."""
    core = entry("core", live=False, cand=False, coreRuns=[False, False, False])
    r = evaluate_gate(inputs([entry(live=False), core]))
    assert (r.passed, r.failed_rule, r.warnings) == (False, "core_live", ["core_live"])
    assert r.scorecard["failed"] == ["core_live"]
    assert r.scorecard["core"]["failingLive"] == 1
    assert r.scorecard["pools"]["core"]["broken"] == 0
    assert gate_mod.split_failed(r.scorecard["failed"]) == ([], ["core_live"])
    assert gate_mod.RULE_TEXT["core_live"] == "a core test fails on the live version too"


def test_core_steady_passes():
    cores = [entry("core", coreRuns=[True, True, True]) for _ in range(3)]
    r = evaluate_gate(inputs([entry(live=False), *cores]))
    assert r.passed and r.scorecard["core"]["ready"] is True


def test_no_gain_fails():
    assert evaluate_gate(inputs([entry(), entry()])).failed_rule == "gain"
    # a hidden fix is not a gain the improver can claim
    assert evaluate_gate(inputs([entry("hidden", live=False)])).failed_rule == "gain"


def test_hidden_regression_fails():
    entries = [entry(live=False), entry("hidden", cand=False, regression=True)]
    r = evaluate_gate(inputs(entries))
    assert r.failed_rule == "regression"
    assert r.scorecard["pools"]["hidden"]["broken"] == 1


def test_quality_lower_fails():
    entries = [
        entry(live=False, liveScore=4, candidateScore=4),
        entry(liveScore=4, candidateScore=3),
    ]
    r = evaluate_gate(inputs(entries))
    assert r.failed_rule == "quality" and r.scorecard["score"] == {"live": 4, "candidate": 3.5}


def test_anchors_below_ninety_percent_fail():
    assert evaluate_gate(inputs(anchors=(8, 10))).failed_rule == "anchors"


@pytest.mark.parametrize("anchors", [(2, 2), None, (0, 0)])
def test_few_anchors_skip_not_fail(anchors):
    r = evaluate_gate(inputs(anchors=anchors))
    assert r.passed and r.scorecard["anchors"]["ready"] is False


def test_cost_over_twenty_percent_fails():
    entries = [entry(live=False), entry(liveCost=1.0, candidateCost=1.21)]
    entries[0].update(liveCost=1.0, candidateCost=1.21)
    assert evaluate_gate(inputs(entries)).failed_rule == "cost_time"
    entries = [entry(live=False), entry(liveCost=1.0, candidateCost=1.2)]
    entries[0].update(liveCost=1.0, candidateCost=1.2)
    assert evaluate_gate(inputs(entries)).passed


def test_time_over_twenty_percent_fails():
    entries = [entry(live=False), entry(liveSeconds=10.0, candidateSeconds=12.5)]
    assert evaluate_gate(inputs(entries)).failed_rule == "cost_time"


def test_cost_and_time_compare_only_cases_both_versions_pass():
    # found by the loop evals: a fixed case's live reply was wrong (a curt reply with no
    # apology, a paragraph instead of a ticket), so its cost and time are no baseline for the
    # right reply; the cases both versions pass show whether the change costs more
    fixed = entry(
        live=False, liveCost=0.0125, candidateCost=0.025, liveSeconds=2.3, candidateSeconds=3.9
    )
    steady = entry(liveCost=0.0117, candidateCost=0.0116, liveSeconds=2.6, candidateSeconds=1.5)
    r = evaluate_gate(inputs([fixed, steady]))
    assert r.passed
    assert r.scorecard["cost"] == {"live": 0.0117, "candidate": 0.0116}
    assert r.scorecard["seconds"] == {"live": 2.6, "candidate": 1.5}
    # with no case both pass, there is nothing to compare: not a failure
    assert evaluate_gate(inputs([fixed])).passed


def test_reach_size_and_clean():
    assert evaluate_gate(inputs(same_reach=False)).failed_rule == "reach"
    assert evaluate_gate(inputs(ops=[ADD] * 4)).failed_rule == "size"
    assert evaluate_gate(inputs(rules_chars=3001)).failed_rule == "size"
    assert evaluate_gate(inputs(rule_problem="A rule.")).failed_rule == "clean"


def test_old_results_without_scores_compare_pass_fail_only():
    # Review Focus 2: Level 7 entries carry no measures at all
    old = [
        {"caseId": "a", "input": "x", "live": False, "candidate": True, "regression": False,
         "failures": []},
        {"caseId": "b", "input": "y", "live": True, "candidate": True, "regression": False,
         "failures": []},
    ]  # fmt: skip
    r = evaluate_gate(inputs(old, anchors=None))
    assert r.passed
    assert r.scorecard["score"] == {"live": None, "candidate": None}
    assert r.scorecard["cost"] == {"live": None, "candidate": None}
    # one side missing a measure: that entry is left out of the comparison
    mixed = [entry(live=False, liveScore=None, candidateScore=1), entry(candidateCost=None)]
    assert evaluate_gate(inputs(mixed)).passed


def test_agent_without_pools_still_gets_a_scorecard():
    # Review Focus 1: no Hidden, no Core, no anchors
    r = evaluate_gate(inputs([entry(live=False)], anchors=None))
    assert r.passed and r.scorecard["core"]["ready"] is False
    assert r.scorecard["anchors"]["ready"] is False
    assert not ready_for_automatic(r.scorecard)


def test_ready_for_automatic_needs_core_hidden_and_anchors():
    entries = [entry(live=False)]
    entries += [entry("core", coreRuns=[True] * 3) for _ in range(3)]
    entries += [entry("hidden") for _ in range(5)]
    assert ready_for_automatic(evaluate_gate(inputs(entries)).scorecard)
    assert not ready_for_automatic(evaluate_gate(inputs(entries[:-1])).scorecard)
    assert not ready_for_automatic(evaluate_gate(inputs(entries, anchors=(2, 2))).scorecard)


# --- the run and the routes ---------------------------------------------------------------------

FIXED = ({"a": True, "b": False, "c": True}, {"a": True, "b": True, "c": True})


def _url(pid, tail=""):
    return f"/api/projects/{pid}/improvements{tail}"


async def _reviewed(app, monkeypatch, tables=FIXED, **setup):
    fr = FakeRuns(*tables)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr, **setup)
    iid = await _start(app, pid, oid, v2)
    row = await _done(app, iid)
    assert row.status == "review", row.error
    return c, pid, iid, fr, row


async def test_run_stores_the_gate_and_scorecard(app, monkeypatch):
    _c, _pid, _iid, _fr, row = await _reviewed(app, monkeypatch)
    assert (row.gate_passed, row.gate_rule) == (True, None)
    card = unseal(row.scorecard_ciphertext, app.state.settings)
    assert card["pools"]["learn"] == {"passed": 3, "total": 3, "fixed": 1, "broken": 0}
    assert card["rules"]["ops"] == 1 and card["core"]["ready"] is False


async def test_improvement_json_carries_scorecard(app, monkeypatch):
    c, pid, iid, _fr, _row = await _reviewed(app, monkeypatch)
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    assert got["gatePassed"] is True and got["gateRule"] is None and got["trigger"] == "owner"
    assert got["scorecard"]["pools"]["learn"]["fixed"] == 1
    assert got["canApprove"] is True


async def _core_failed(app, monkeypatch):
    """A core case passes its first candidate run and fails the next two."""
    from test_level8_run_pools import PoolRuns, _capture, _pools

    fr = PoolRuns(
        {"a": True, "b": False, "c": True},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "learn", "c": "core"},
        script={("cand", "c"): ["pass", "fail", "fail"]},
    )
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review", row.error
    return c, pid, row


async def test_core_failure_is_not_a_regression(app, monkeypatch):
    """A core case whose three candidate runs don't all pass fails gate rule `core`;
    `regressions` counts only Learn and Hidden cases that broke."""
    _c, _pid, row = await _core_failed(app, monkeypatch)
    assert row.regressions == 0 and (row.gate_passed, row.gate_rule) == (False, "core")
    core = next(r for r in _results(app, row) if r["pool"] == "core")
    assert core["regression"] is False and core["coreRuns"] == [True, False, False]


async def test_approve_refuses_core_failure(app, monkeypatch):
    c, pid, row = await _core_failed(app, monkeypatch)
    iid = row.id
    got = (await c.get(_url(pid, f"/{iid}"))).json()
    blocked = "This proposal fails a check that can't be waived: a core test failed."
    assert (got["canApprove"], got["approveBlocked"]) == (False, blocked)
    assert got["canRetry"] is True  # the improver may try again
    for body in ({}, {"acceptWarnings": True}):
        r = await c.post(_url(pid, f"/{iid}/approve"), json=body)
        assert (r.status_code, r.json()["detail"]) == (409, blocked)


async def test_core_failing_on_live_too_can_be_approved_with_a_warning(app, monkeypatch):
    """A core case failing on the live version and the candidate leaves the proposal
    approvable (with the warning accepted), and no retry is offered: the improver never sees
    core cases, so it can't fix it."""
    from test_level8_run_pools import PoolRuns, _capture, _pools

    fr = PoolRuns(
        {"a": True, "b": False, "c": False},
        {"a": True, "b": True, "c": False},
        {"a": "learn", "b": "learn", "c": "core"},
    )
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review", row.error
    assert (row.gate_passed, row.gate_rule) == (False, "core_live")
    got = (await c.get(_url(pid, f"/{row.id}"))).json()
    assert got["canApprove"] is True and got["approveBlocked"] is None
    assert got["canRetry"] is False
    assert got["scorecard"]["core"]["failingLive"] == 1
    assert (await c.post(_url(pid, f"/{row.id}/retry"), json={})).status_code == 409
    r = await c.post(_url(pid, f"/{row.id}/approve"), json={})
    assert r.status_code == 409
    assert "a core test fails on the live version too" in r.json()["detail"]
    r = await c.post(_url(pid, f"/{row.id}/approve"), json={"acceptWarnings": True})
    assert r.status_code == 200, r.text


async def test_approve_refuses_a_regression(app, monkeypatch):
    tables = ({"a": True, "b": False, "c": True}, {"a": False, "b": True, "c": True})
    fr = FakeRuns(*tables, live_rerun={"a": True}, cand_rerun={"a": False})
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.regressions, row.gate_rule) == (1, "regression")
    r = await c.post(_url(pid, f"/{row.id}/approve"), json={"acceptWarnings": True})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "This proposal fails a check that can't be waived: it breaks tests that passed before."
    )


async def test_approve_needs_accept_for_warnings(app, monkeypatch):
    # the candidate fixes the failing case but costs far more than the live version
    async def costly(app_, project_id, owner_id, build_id, case_ids=None):
        out = await fr(app_, project_id, owner_id, build_id, case_ids)
        for r in out:
            r["cost_usd"] = 0.01 if build_id == fr.base else 1.0
        return out

    fr = FakeRuns(*FIXED)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    monkeypatch.setattr(improve_run, "run_saved", costly)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.status, row.gate_passed, row.gate_rule) == ("review", False, "cost_time")
    got = (await c.get(_url(pid, f"/{row.id}"))).json()
    assert got["canApprove"] is True and got["scorecard"]["failed"] == ["cost_time"]
    r = await c.post(_url(pid, f"/{row.id}/approve"), json={})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "This proposal has warnings: it costs or takes over 20% more than the live version on "
        "tests both pass, or over twice as much overall. "
        "Approve again to accept them."
    )
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, row.id)).status == "review"
    r = await c.post(_url(pid, f"/{row.id}/approve"), json={"acceptWarnings": True})
    assert r.status_code == 200, r.text
    async with app.state.sessionmaker() as s:
        assert (await s.get(Improvement, row.id)).status == "approved"


async def test_quality_rescore_keeps_the_second_pair(app, monkeypatch):
    """A candidate that scores lower is scored once more on both outputs; the second pair
    stands."""

    async def scored(app_, project_id, owner_id, build_id, case_ids=None):
        out = await fr(app_, project_id, owner_id, build_id, case_ids)
        live = build_id == fr.base
        for r in out:
            r["score"] = 4 if live else 3
            r["output"] = "live reply" if live else "candidate reply"
        return out

    calls = []

    async def rescore(app_, owner_id, job, case_input, output, rubric=None, project_id=None):
        calls.append((case_input, output))
        return 5

    fr = FakeRuns(*FIXED)
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    monkeypatch.setattr(improve_run, "run_saved", scored)
    monkeypatch.setattr(improve_run, "score_reply", rescore)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.gate_passed, row.gate_rule) == (True, None), row.gate_rule
    results = _results(app, row)
    assert all((r["liveScore"], r["candidateScore"]) == (5, 5) for r in results)
    assert len(calls) == 6 and ("I want my money back", "candidate reply") in calls
    assert all("output" not in r for r in results)  # replies aren't kept in the comparison


async def test_anchors_reach_the_gate(app, monkeypatch):
    seen = {}

    async def fake_agreement(app_, owner_id, project_id, job, anchors):
        seen["anchors"] = anchors
        return (1, 4)

    monkeypatch.setattr(improve_run, "anchor_agreement", fake_agreement)
    _c, _pid, _iid, _fr, row = await _reviewed(app, monkeypatch)
    assert (row.gate_passed, row.gate_rule) == (False, "anchors")
    card = unseal(row.scorecard_ciphertext, app.state.settings)
    assert card["anchors"] == {"agreed": 1, "judged": 4, "ready": True}
    assert seen["anchors"] == []


async def test_a_candidate_that_changes_more_than_rules_is_blocked(app, monkeypatch):
    from test_improve_run import FakeBuild

    class Wider(FakeBuild):
        async def __call__(self, app_, project_id, prd_version, slots):
            return await super().__call__(
                app_, project_id, prd_version, {**slots, "prompt.md": "Something else."}
            )

    _c, _pid, _iid, _fr, row = await _reviewed(app, monkeypatch, fake_build=Wider())
    assert (row.gate_passed, row.gate_rule) == (False, "reach")


def test_gate_sentences():
    assert gate_mod.GATE_BLOCKED == "This proposal fails a check that can't be waived: {rule}."
    assert gate_mod.RULE_TEXT["reach"] == "it changes more than the learned rules"
    assert gate_mod.RULE_TEXT["clean"] == "a rule talks about tests or approvals"


TOOL = {"name": "web_search", "description": "Search the web.", "input_schema": {"type": "object"}}


async def _reach_with(app, monkeypatch, change):
    """A review where the base build offers TOOL and the candidate's agent.yaml is the base's
    with `change(data)` applied."""
    import yaml
    from sqlalchemy import select
    from test_improve_run import FakeBuild

    from zerolag.generate.models import BuildFile

    async def edit(s, build_id, fn):
        f = await s.scalar(
            select(BuildFile).where(BuildFile.build_id == build_id, BuildFile.path == "agent.yaml")
        )
        data = yaml.safe_load(f.content)
        fn(data)
        f.content = yaml.safe_dump(data)

    class Edited(FakeBuild):
        async def __call__(self, app_, project_id, prd_version, slots):
            async with app_.state.sessionmaker() as s:
                await edit(s, self.source, lambda d: d.update(tools=[TOOL]))
                await s.commit()
            b = await super().__call__(app_, project_id, prd_version, slots)
            async with app_.state.sessionmaker() as s:
                await edit(s, b.id, change)
                await s.commit()
            return b

    _c, _pid, _iid, _fr, row = await _reviewed(app, monkeypatch, fake_build=Edited())
    return row


async def test_tool_text_alone_keeps_reach(app, monkeypatch):
    # Zerolag's registry text for a tool changed since the base build: not the improver's doing
    def change(data):
        data["tools"] = [{**TOOL, "description": "Search the web, newer words."}]

    row = await _reach_with(app, monkeypatch, change)
    assert (row.gate_passed, row.gate_rule) == (True, None)


async def test_a_different_tool_fails_reach(app, monkeypatch):
    def change(data):
        data["tools"] = [{**TOOL, "name": "read_page"}]

    row = await _reach_with(app, monkeypatch, change)
    assert (row.gate_passed, row.gate_rule) == (False, "reach")


async def test_a_changed_model_fails_reach(app, monkeypatch):
    def change(data):
        data["model"] = "some-other-model"

    row = await _reach_with(app, monkeypatch, change)
    assert (row.gate_passed, row.gate_rule) == (False, "reach")


async def test_a_changed_cases_slot_fails_reach(app, monkeypatch):
    from test_improve_run import FakeBuild

    class Cases(FakeBuild):
        async def __call__(self, app_, project_id, prd_version, slots):
            return await super().__call__(
                app_, project_id, prd_version, {**slots, "tests/cases.yaml": "- other\n"}
            )

    _c, _pid, _iid, _fr, row = await _reviewed(app, monkeypatch, fake_build=Cases())
    assert (row.gate_passed, row.gate_rule) == (False, "reach")


@pytest.mark.parametrize("missing", ["absent", "none"])
def test_core_entry_without_live_result_blocks(missing):
    """A core entry with no live result (never run on the live version) that fails on the
    candidate is something the candidate can't be shown not to have broken: rule `core`."""
    core = entry("core", cand=False, coreRuns=[False, False, False])
    if missing == "absent":
        del core["live"]
    else:
        core["live"] = None
    r = evaluate_gate(inputs([entry(live=False), core]))
    assert (r.passed, r.failed_rule, r.warnings) == (False, "core", [])
    assert r.scorecard["core"]["failingLive"] == 0
    assert r.scorecard["pools"]["core"]["broken"] == 1


def test_reach_ignores_tool_order():
    def files(*tools):
        lines = "".join(f"  - name: {t}\n    description: d\n" for t in tools)
        return {"agent.yaml": f"template: chat\ntools:\n{lines}", "prompt.md": "Be kind."}

    assert improve_run._reach_view(files("a", "b")) == improve_run._reach_view(files("b", "a"))
    assert improve_run._reach_view(files("a", "b")) != improve_run._reach_view(files("a", "c"))


def test_fixed_cases_costing_far_more_fail():
    # a rule that costs 5x on the kind of question it fixes, with no case of that kind that both
    # versions pass: the 2x bound over every entry still catches it
    assert MAX_TOTAL_RATIO == 2.0
    fixed = entry(live=False, liveCost=0.01, candidateCost=0.05)
    steady = entry(liveCost=0.01, candidateCost=0.01)
    r = evaluate_gate(inputs([fixed, steady]))
    assert r.failed_rule == "cost_time"
    slow = entry(live=False, liveSeconds=2.0, candidateSeconds=10.0)
    assert evaluate_gate(inputs([slow, entry()])).failed_rule == "cost_time"


def test_this_rounds_eval_figures_pass():
    # the loop evals' Ticket writer and Reply writer: +31% cost, +26% time over every entry,
    # no rise on the cases both versions pass
    tickets = [
        entry(
            live=False,
            liveCost=0.01224,
            candidateCost=0.025088,
            liveSeconds=2.21,
            candidateSeconds=3.33,
        ),
        entry(
            live=False,
            liveCost=0.039044,
            candidateCost=0.026728,
            liveSeconds=5.86,
            candidateSeconds=4.18,
        ),
        entry(
            live=False,
            liveCost=0.012932,
            candidateCost=0.025098,
            liveSeconds=2.60,
            candidateSeconds=3.16,
        ),
        entry(
            pool="hidden",
            live=False,
            liveCost=0.012868,
            candidateCost=0.025044,
            liveSeconds=2.95,
            candidateSeconds=4.30,
        ),
        entry(
            pool="hidden",
            live=False,
            liveCost=0.01397,
            candidateCost=0.02478,
            liveSeconds=3.68,
            candidateSeconds=2.92,
        ),
        entry(
            pool="core",
            coreRuns=[True] * 3,
            liveCost=0.011742,
            candidateCost=0.011558,
            liveSeconds=2.61,
            candidateSeconds=1.46,
        ),
        entry(
            pool="core",
            coreRuns=[True] * 3,
            liveCost=0.011954,
            candidateCost=0.0116,
            liveSeconds=2.12,
            candidateSeconds=1.20,
        ),
    ]
    assert evaluate_gate(inputs(tickets)).passed
    replies = [
        entry(
            live=False,
            liveCost=0.012454,
            candidateCost=0.014092,
            liveSeconds=3.15,
            candidateSeconds=3.94,
        ),
        entry(
            live=False,
            liveCost=0.012012,
            candidateCost=0.01422,
            liveSeconds=2.27,
            candidateSeconds=3.85,
        ),
        entry(
            live=False,
            liveCost=0.012866,
            candidateCost=0.013084,
            liveSeconds=2.95,
            candidateSeconds=2.77,
        ),
        entry(
            pool="hidden",
            live=False,
            liveCost=0.012814,
            candidateCost=0.014132,
            liveSeconds=2.66,
            candidateSeconds=4.01,
        ),
        entry(
            pool="hidden",
            live=False,
            liveCost=0.012632,
            candidateCost=0.01356,
            liveSeconds=2.48,
            candidateSeconds=3.01,
        ),
        entry(
            pool="core",
            coreRuns=[True] * 3,
            liveCost=0.01101,
            candidateCost=0.011238,
            liveSeconds=0.94,
            candidateSeconds=0.99,
        ),
        entry(
            pool="core",
            coreRuns=[True] * 3,
            liveCost=0.011056,
            candidateCost=0.011304,
            liveSeconds=1.12,
            candidateSeconds=0.99,
        ),
    ]
    assert evaluate_gate(inputs(replies)).passed


def test_the_cost_sentence_names_both_bounds():
    assert RULE_TEXT["cost_time"] == (
        "it costs or takes over 20% more than the live version on tests both pass, "
        "or over twice as much overall"
    )
