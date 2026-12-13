"""Level 8: the improvement run uses the pools. The improver sees Learn failures only; Core cases
run three times on the candidate; the comparison carries scores, costs and times."""

from sqlalchemy import update
from test_improve_run import (
    INPUTS,
    FakeRuns,
    _done,
    _key,  # noqa: F401
    _results,
    _setup,
    _start,
)

from zerolag.improve import run as improve_run
from zerolag.improve.improver import Proposal
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions.models import SavedCase

GOOD = Proposal(
    "- Ask for the order number.",
    "Asks for the order number first.",
    [{"op": "add", "text": "Ask for the order number."}],
)


class PoolRuns(FakeRuns):
    """FakeRuns whose results carry their pool and measures, with scripted outcomes per call:
    `script[(side, letter)]` is a list of "pass" | "fail" | "flaky", one taken per run."""

    def __init__(self, live, cand, pools, script=None):
        super().__init__(live, cand)
        self.pools = pools
        self.script = {k: list(v) for k, v in (script or {}).items()}

    async def __call__(self, app, project_id, owner_id, build_id, case_ids=None):
        self.calls.append((build_id, case_ids))
        side = "live" if build_id == self.base else "cand"
        letters = {v: k for k, v in self.ids.items()}
        wanted = case_ids if case_ids is not None else list(self.ids.values())
        out = []
        for i, cid in enumerate(wanted):
            letter = letters[cid]
            queued = self.script.get((side, letter))
            if queued:
                outcome = queued.pop(0)
            else:
                ok = (self.live if side == "live" else self.cand)[letter]
                outcome = "pass" if ok else "fail"
            ok = outcome != "fail"
            out.append(
                {
                    "index": i,
                    "input": INPUTS[letter],
                    "passed": ok,
                    "flaky": outcome == "flaky",
                    "failures": [] if ok else [f"Judge: secret rubric {letter}"],
                    "needs_documents": False,
                    "score": 4 if side == "live" else 5,
                    "cost_usd": 0.01 if side == "live" else 0.02,
                    "seconds": 1.0 if side == "live" else 1.5,
                    "caseId": cid,
                    "pool": self.pools[letter],
                }
            )
        return out


async def _pools(app, fr: PoolRuns) -> None:
    async with app.state.sessionmaker() as s:
        for letter, pool in fr.pools.items():
            await s.execute(
                update(SavedCase).where(SavedCase.id == fr.ids[letter]).values(pool=pool)
            )
        await s.commit()


def _capture(monkeypatch) -> list[dict]:
    seen: list[dict] = []

    async def fake_propose(app_, owner_id, project_id, **kw):
        seen.append(kw)
        return GOOD

    monkeypatch.setattr(improve_run, "propose", fake_propose)
    return seen


async def test_improver_sees_only_learn_failures(app, monkeypatch):
    # every case fails on live: a is Learn, b Hidden, c Core
    fr = PoolRuns(
        {"a": False, "b": False, "c": False},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "hidden", "c": "core"},
    )
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    seen = _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review", row.error
    sent = seen[0]["failing"]
    assert {c.input for c in sent} == {INPUTS["a"]}
    assert seen[0]["regressed"] is None


async def test_only_hidden_and_core_failing_is_nothing_to_learn(app, monkeypatch):
    fr = PoolRuns(
        {"a": True, "b": False, "c": False},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "hidden", "c": "core"},
    )
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    seen = _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.status, row.error) == ("failed", improve_run.NOTHING_TO_LEARN)
    assert seen == []
    assert row.error == (
        "Only hidden or core tests fail, and the improver doesn't see those. "
        "Add feedback or edit the tests."
    )


def _entry(results: list[dict], case_id: str) -> dict:
    (e,) = [r for r in results if r["caseId"] == case_id]
    return e


async def test_core_runs_three_times_and_flaky_fails(app, monkeypatch):
    # the core case passes, passes, then passes only on its retry (flaky) on the candidate
    fr = PoolRuns(
        {"a": False, "b": True, "c": True},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "hidden", "c": "core"},
        script={("cand", "c"): ["pass", "pass", "flaky"]},
    )
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review", row.error
    results = _results(app, row)
    core = _entry(results, fr.ids["c"])
    assert core["coreRuns"] == [True, True, False]
    assert core["live"] and not core["candidate"]
    # the two extra runs are core cases only, on the candidate
    extra = [ids for build, ids in fr.calls if build != fr.base and ids is not None]
    assert extra == [[fr.ids["c"]], [fr.ids["c"]]]
    assert "coreRuns" not in _entry(results, fr.ids["a"])
    assert row.candidate_passed == 2


async def test_core_three_of_three_passes(app, monkeypatch):
    fr = PoolRuns(
        {"a": False, "b": True, "c": True},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "hidden", "c": "core"},
    )
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    core = _entry(_results(app, row), fr.ids["c"])
    assert core["coreRuns"] == [True, True, True] and core["candidate"]
    assert not core["regression"] and row.regressions == 0


async def test_comparison_carries_scores_and_costs(app, monkeypatch):
    fr = PoolRuns(
        {"a": False, "b": True, "c": True},
        {"a": True, "b": True, "c": True},
        {"a": "learn", "b": "hidden", "c": "learn"},
    )
    _c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    _capture(monkeypatch)
    row = await _done(app, await _start(app, pid, oid, v2))
    results = _results(app, row)
    e = results[0]
    assert {"liveScore", "candidateScore", "liveCost", "candidateCost", "pool"} <= set(e)
    assert (e["liveScore"], e["candidateScore"]) == (4, 5)
    assert (e["liveCost"], e["candidateCost"]) == (0.01, 0.02)
    assert (e["liveSeconds"], e["candidateSeconds"]) == (1.0, 1.5)
    assert _entry(results, fr.ids["b"])["pool"] == "hidden"


async def test_retry_sends_learn_regressions_only(app, monkeypatch):
    # attempt 1 broke a Learn case (b) and a Hidden one (c); the retry tells the improver only b
    fr = PoolRuns(
        {"a": False, "b": True, "c": True},
        {"a": True, "b": False, "c": False},
        {"a": "learn", "b": "learn", "c": "hidden"},
    )
    fr.live_rerun = {"b": True, "c": True}
    fr.cand_rerun = {"b": False, "c": False}
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _pools(app, fr)
    seen = _capture(monkeypatch)
    iid = await _start(app, pid, oid, v2)
    row = await _done(app, iid)
    assert row.status == "review" and row.regressions == 2
    stored = _results(app, row)
    assert {r["pool"] for r in stored if r["regression"]} == {"learn", "hidden"}
    r = await c.post(f"/api/projects/{pid}/improvements/{iid}/retry", json={})
    assert r.status_code == 202, r.text
    await _done(app, iid)
    assert {x.input for x in seen[1]["regressed"]} == {INPUTS["b"]}
    assert {x.input for x in seen[1]["failing"]} == {INPUTS["a"]}


async def test_run_saved_results_carry_their_pool(app, upstream_mock, monkeypatch):
    from test_case_runs import Judge
    from test_case_runs import _setup as runs_setup
    from test_level8_score import _build_id

    async def no_score(*_a, **_k):
        return None

    monkeypatch.setattr(runs, "score_reply", no_score)
    _c, pid = await runs_setup(app, upstream_mock, Judge())
    oid, build_id = await _build_id(app, pid)
    async with app.state.sessionmaker() as s:
        first = (await saved.load_cases(s, app, pid))[0][0]
        await s.execute(update(SavedCase).where(SavedCase.id == first).values(pool="core"))
        await s.commit()
    async with app.state.sessionmaker() as s:
        loaded = await saved.load_cases(s, app, pid)
    assert [pool for _id, _case, pool in loaded] == ["core", "learn"]
    results = await runs.run_saved(app, pid, oid, build_id)
    assert [r["pool"] for r in results] == ["core", "learn"]
