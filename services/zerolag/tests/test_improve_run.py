"""The improvement run: live vs candidate on the saved tests, regressions re-checked, a proposal."""

import asyncio

import pytest
import yaml
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_case_runs import Judge
from test_generate_build import _login
from test_versions import _two_versions_with_files

from zerolag.assistant.runtime import ModelError, seal, unseal
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.build import initial_stages
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import join_rules, split_rules
from zerolag.improve import run as improve_run
from zerolag.improve.models import Improvement
from zerolag.versions import runs

GOOD_RULES = "- Ask for the order number."
GOOD = {
    "ops": [{"op": "add", "text": "Ask for the order number."}],
    "sentence": "Asks for the order number first.",
}
INPUTS = {"a": "I want my money back", "b": "Order 123 never arrived", "c": "Can I sue you?"}


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class FakeRuns:
    """Stands in for `runs.run_saved`: pass/fail tables by letter for the live build and the
    candidate, and for their re-runs (calls with `case_ids`)."""

    def __init__(self, live, cand=None, live_rerun=None, cand_rerun=None, gate=None):
        self.live, self.cand = live, cand or {}
        self.live_rerun, self.cand_rerun = live_rerun or {}, cand_rerun or {}
        self.gate = gate
        self.calls: list[tuple[str, list[str] | None]] = []
        self.ids: dict[str, str] = {}  # letter -> case id
        self.base = ""

    async def __call__(self, app, project_id, owner_id, build_id, case_ids=None):
        self.calls.append((build_id, case_ids))
        if self.gate is not None:
            await self.gate.wait()
        live = build_id == self.base
        if case_ids is None:
            table = self.live if live else self.cand
        else:
            table = self.live_rerun if live else self.cand_rerun
        letters = {v: k for k, v in self.ids.items()}
        wanted = case_ids if case_ids is not None else list(self.ids.values())
        out = []
        for i, cid in enumerate(wanted):
            letter = letters[cid]
            ok = table[letter]
            out.append(
                {
                    "index": i,
                    "input": INPUTS[letter],
                    "passed": ok,
                    "flaky": False,
                    "failures": [] if ok else [f"Judge: secret rubric {letter}"],
                    "needs_documents": False,
                    "caseId": cid,
                }
            )
        return out


class FakeBuild:
    """Stands in for `build_candidate`: a candidate build carrying the source build's files with
    the given slots (as a real candidate: the base build's slots with new rules)."""

    def __init__(self, status="ready", error=None):
        self.status, self.error = status, error
        self.calls: list[tuple[int, dict[str, str]]] = []
        self.source = ""  # _setup sets the base build

    async def __call__(self, app, project_id, prd_version, slots):
        self.calls.append((prd_version, dict(slots)))
        async with app.state.sessionmaker() as s:
            from zerolag.builder.models import Project

            p = await s.get(Project, project_id)
            b = Build(
                project_id=project_id,
                owner_id=p.owner_id,
                prd_version=prd_version,
                candidate=True,
                status=self.status,
                error=self.error,
                stages=initial_stages(),
                cases=[],
                checks=[],
            )
            s.add(b)
            await s.flush()
            files = {
                f.path: f.content
                for f in await s.scalars(select(BuildFile).where(BuildFile.build_id == self.source))
            }
            files.update(slots)
            s.add_all(BuildFile(build_id=b.id, path=p, content=c) for p, c in files.items())
            await s.commit()
            await s.refresh(b)
            return b


async def _setup(app, monkeypatch, fake_runs, fake_build=None, judge=None):
    c, oid = await _login(app)
    pid, _b1, b2, (_v1, v2) = await _two_versions_with_files(app, oid)
    for old in (await c.get(f"/api/projects/{pid}/cases")).json()["cases"]:
        assert (await c.delete(f"/api/projects/{pid}/cases/{old['id']}")).status_code == 204
    for letter, text in INPUTS.items():
        case = {"example": 0, "input": text, "checks": [{"kind": "contains", "value": "x"}]}
        r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
        assert r.status_code == 201, r.text
        fake_runs.ids[letter] = r.json()["id"]
    fake_runs.base = b2
    fake_build = fake_build or FakeBuild()
    fake_build.source = fake_build.source or b2
    judge = judge or Judge(GOOD)
    app.state.assistant_model_caller = judge
    monkeypatch.setattr(improve_run, "run_saved", fake_runs)
    monkeypatch.setattr(improve_run, "build_candidate", fake_build)
    return c, oid, pid, v2, fake_build, judge


async def _items(app, pid, oid, ids, spec) -> dict[str, str]:
    """spec: [(name, letter, status, correction)] -> {name: item id}"""
    out = {}
    async with app.state.sessionmaker() as s:
        for name, letter, status, correction in spec:
            sealed = fb_store.seal_content({"correction": correction}, app.state.settings)
            item = FeedbackItem(
                project_id=pid, owner_id=oid, source="owner", run_id=f"run_{name}",
                rating="down", content_ciphertext=sealed, status=status, case_id=ids[letter],
            )  # fmt: skip
            s.add(item)
            await s.flush()
            out[name] = item.id
        await s.commit()
    return out


async def _old_stamp(app, build_id: str) -> None:
    """The build reads as made on an older version of its template."""
    async with app.state.sessionmaker() as s:
        f = await s.scalar(
            select(BuildFile).where(BuildFile.build_id == build_id, BuildFile.path == "agent.yaml")
        )
        data = yaml.safe_load(f.content)
        data["template"] = data["template"].partition("@")[0] + "@0.1"
        f.content = yaml.safe_dump(data)
        await s.commit()


async def _start(app, pid, oid, version, **fields) -> str:
    async with app.state.sessionmaker() as s:
        row = Improvement(
            project_id=pid, owner_id=oid, base_version_id=version.id, status="running", **fields
        )
        s.add(row)
        await s.commit()
        iid = row.id
    assert runs.reserve(pid)
    improve_run.start(app, iid, pid)
    return iid


async def _done(app, iid) -> Improvement:
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    async with app.state.sessionmaker() as s:
        return await s.get(Improvement, iid)


def _results(app, row) -> list[dict]:
    return unseal(row.results_ciphertext, app.state.settings)


async def _base_prompt(app, build_id) -> str:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(BuildFile.content).where(
                BuildFile.build_id == build_id, BuildFile.path == "prompt.md"
            )
        )


async def test_happy_path_reaches_review(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": False}, {"a": True, "b": True, "c": True})
    _c, oid, pid, v2, fb, judge = await _setup(app, monkeypatch, fr)
    items = await _items(
        app, pid, oid, fr.ids,
        [
            ("b1", "b", "case_added", "Say sorry and look it up."),
            ("c1", "c", "case_added", None),
            ("a1", "a", "case_added", "fine already"),
            ("b2", "b", "received", "not linked yet"),
        ],
    )  # fmt: skip
    iid = await _start(app, pid, oid, v2)
    row = await _done(app, iid)

    assert (row.status, row.stage, row.error) == ("review", None, None)
    assert (row.live_passed, row.live_total) == (1, 3)
    assert (row.candidate_passed, row.candidate_total, row.regressions) == (3, 3, 0)
    assert (row.new_rules, row.sentence) == (GOOD_RULES, GOOD["sentence"])
    assert sorted(row.feedback_ids) == sorted([items["b1"], items["c1"]])
    assert row.finished_at is not None and row.candidate_build_id is not None
    results = _results(app, row)
    assert [r["caseId"] for r in results] == [fr.ids["a"], fr.ids["b"], fr.ids["c"]]
    assert results[1] == {
        "caseId": fr.ids["b"],
        "input": INPUTS["b"],
        "live": False,
        "candidate": True,
        "regression": False,
        "failures": ["Judge: secret rubric b"],
        # Level 8: its pool and both sides' measures (this fake run reports none)
        "pool": "learn",
        "liveScore": None,
        "candidateScore": None,
        "liveCost": None,
        "candidateCost": None,
        "liveSeconds": None,
        "candidateSeconds": None,
    }
    # one full run on each build, no re-runs
    assert fr.calls == [(fr.base, None), (row.candidate_build_id, None)]
    # the improver saw the failing cases and their corrections, never a rubric
    user = judge.calls[0]["messages"][0]["content"]
    assert "Say sorry and look it up." in user and INPUTS["c"] in user
    assert "secret rubric" not in user and "not linked yet" not in user
    assert "fine already" not in user
    # the candidate is the base build's slots with the new rules
    base = await _base_prompt(app, fr.base)
    ((prd_version, slots),) = fb.calls
    assert prd_version == 1
    assert slots["prompt.md"] == join_rules(split_rules(base)[0], GOOD_RULES)
    assert set(slots) == {"prompt.md", "tests/cases.yaml"}
    async with app.state.sessionmaker() as s:
        rows = {i.id: i for i in await s.scalars(select(FeedbackItem))}
    assert (rows[items["b1"]].status, rows[items["b1"]].version_number) == ("proposed", 3)
    assert rows[items["c1"]].status == "proposed"
    assert rows[items["a1"]].status == "case_added" and rows[items["b2"]].status == "received"
    assert runs.reserve(pid)  # the slot is free again
    runs.release(pid)


async def test_regression_needs_the_rerun_to_agree(app, monkeypatch):
    fr = FakeRuns(
        {"a": True, "b": False, "c": True},
        {"a": False, "b": True, "c": True},
        live_rerun={"a": True},
        cand_rerun={"a": False},
    )
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review" and row.regressions == 1
    assert (row.live_passed, row.candidate_passed) == (2, 2)
    a = _results(app, row)[0]
    assert (a["live"], a["candidate"], a["regression"]) == (True, False, True)
    assert a["failures"] == ["Judge: secret rubric a"]
    assert (fr.base, [fr.ids["a"]]) in fr.calls
    assert (row.candidate_build_id, [fr.ids["a"]]) in fr.calls


async def test_flaky_difference_is_not_a_regression(app, monkeypatch):
    fr = FakeRuns(
        {"a": True, "b": False, "c": True},
        {"a": False, "b": True, "c": True},
        live_rerun={"a": True},
        cand_rerun={"a": True},
    )
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "review" and row.regressions == 0
    assert row.candidate_passed == 3
    a = _results(app, row)[0]
    assert (a["candidate"], a["regression"], a["failures"]) == (True, False, [])


async def test_everything_passing_is_nothing_to_improve(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": True, "c": True})
    _c, oid, pid, v2, fb, judge = await _setup(app, monkeypatch, fr)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "failed" and row.stage is None
    assert row.error == "Every saved test already passes, so there is nothing to improve."
    assert judge.calls == [] and fb.calls == []
    assert runs.reserve(pid)
    runs.release(pid)


async def test_cannot_improve_fails_with_its_sentence(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": True})
    judge = Judge({"cannot": "It needs a refund tool."})
    _c, oid, pid, v2, fb, _j = await _setup(app, monkeypatch, fr, judge=judge)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "failed" and row.error == (
        "The improver couldn't fix this with rules alone: It needs a refund tool. "
        "Change the plan in the builder instead."
    )
    assert fb.calls == []
    assert (row.live_passed, row.live_total) == (2, 3)  # kept for a retry
    assert [r["live"] for r in _results(app, row)] == [True, False, True]


async def test_failed_candidate_build_fails_plainly(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": True})
    fb = FakeBuild("build_failed", "The agent's test cases failed.")
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr, fake_build=fb)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert row.status == "failed"
    assert row.error == "The candidate didn't build: The agent's test cases failed."
    assert row.candidate_build_id is not None
    assert row.new_rules == GOOD_RULES  # a retry can show these as <previous>
    assert len(fr.calls) == 1


async def test_cap_reached_fails_with_the_cap_sentence(app, monkeypatch):
    cap = "You've reached your daily spending limit of $1.00. It renews at 00:00 UTC on 16 Dec (in 3 h 12 m)."
    fr = FakeRuns({"a": True, "b": False, "c": True})
    judge = Judge(error=ModelError(cap))
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr, judge=judge)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.status, row.error) == ("failed", cap)


async def test_unexpected_error_is_a_plain_sentence(app, monkeypatch):
    fr = FakeRuns({"a": True, "b": False, "c": True})
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)

    async def boom(*a, **k):
        raise RuntimeError("secret http://internal")

    monkeypatch.setattr(improve_run, "build_candidate", boom)
    row = await _done(app, await _start(app, pid, oid, v2))
    assert (row.status, row.error) == ("failed", "The improvement couldn't finish.")


async def test_retry_reuses_live_results_and_sends_regressions(app, monkeypatch):
    fr = FakeRuns({}, {"a": True, "b": True, "c": False})
    _c, oid, pid, v2, _fb, judge = await _setup(app, monkeypatch, fr)
    ids = fr.ids
    # attempt 1 reached review: the items of the cases it fixed are `proposed` in v3
    items = await _items(
        app, pid, oid, ids,
        [
            ("b1", "b", "proposed", "Say sorry and look it up."),
            ("c1", "c", "proposed", "Never give legal advice."),
        ],
    )  # fmt: skip
    async with app.state.sessionmaker() as s:
        for it in await s.scalars(select(FeedbackItem).where(FeedbackItem.project_id == pid)):
            it.version_number = 3
        await s.commit()
    before = [
        {"caseId": ids["a"], "input": INPUTS["a"], "live": True, "candidate": False,
         "regression": True, "failures": ["reply doesn't contain 'order'"]},
        {"caseId": ids["b"], "input": INPUTS["b"], "live": False, "candidate": True,
         "regression": False, "failures": ["Judge: secret rubric b"]},
        {"caseId": ids["c"], "input": INPUTS["c"], "live": False, "candidate": True,
         "regression": False, "failures": ["reply is empty"]},
    ]  # fmt: skip
    iid = await _start(
        app, pid, oid, v2,
        attempt=2, new_rules="- old try", sentence="Old.", regressions=1,
        results_ciphertext=seal(before, app.state.settings),
        live_passed=1, live_total=3, candidate_passed=2, candidate_total=3,
        feedback_ids=[items["b1"], items["c1"]],
    )  # fmt: skip
    row = await _done(app, iid)
    assert row.status == "review" and row.attempt == 2
    assert all(build != fr.base for build, _ in fr.calls)  # live not run again
    assert (row.live_passed, row.live_total, row.candidate_passed) == (1, 3, 2)
    assert row.regressions == 0 and row.new_rules == GOOD_RULES
    user = judge.calls[0]["messages"][0]["content"]
    assert "<previous>\n- old try\n</previous>" in user
    regressed = user.split("<regressed>", 1)[1]
    assert INPUTS["a"] in regressed and "reply doesn't contain 'order'" in regressed
    failing = user.split("<previous>", 1)[0]
    assert INPUTS["b"] in failing and INPUTS["a"] not in failing
    # attempt 1's proposed items are back in play: their corrections reach the improver
    assert "Say sorry and look it up." in failing and "Never give legal advice." in failing
    assert "secret rubric" not in user
    # b passes on the new candidate: proposed again; c doesn't: back to case_added
    assert row.feedback_ids == [items["b1"]]
    async with app.state.sessionmaker() as s:
        b1 = await s.get(FeedbackItem, items["b1"])
        c1 = await s.get(FeedbackItem, items["c1"])
    assert (b1.status, b1.version_number) == ("proposed", 3)
    assert (c1.status, c1.version_number, c1.status_note) == ("case_added", None, None)


async def test_run_holds_the_agents_run_slot(app, monkeypatch):
    gate = asyncio.Event()
    fr = FakeRuns({"a": True, "b": False, "c": True}, {"a": True, "b": True, "c": True}, gate=gate)
    c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)
    iid = await _start(app, pid, oid, v2)
    for _ in range(100):
        if fr.calls:
            break
        await asyncio.sleep(0.01)
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert row.stage == "Running the saved tests on v2"
        assert not improve_run.end_if_interrupted(row)  # this process owns it
    r = await c.post(f"/api/projects/{pid}/cases/runs", json={"version": 2})
    assert (r.status_code, r.json()["detail"]) == (409, runs.IMPROVING)
    gate.set()
    row = await _done(app, iid)
    assert row.status == "review"
    assert runs.reserve(pid)
    runs.release(pid)


async def test_interrupted_row_reads_failed_and_frees_the_slot(app, monkeypatch):
    fr = FakeRuns({})
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)
    async with app.state.sessionmaker() as s:
        row = Improvement(
            project_id=pid, owner_id=oid, base_version_id=v2.id, status="running",
            stage="Writing new rules",
        )  # fmt: skip
        s.add(row)
        await s.commit()
        iid = row.id
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        assert improve_run.end_if_interrupted(row)
        await s.commit()
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
    assert (row.status, row.error, row.stage) == ("failed", improve_run.INTERRUPTED, None)
    assert improve_run.INTERRUPTED == "The improvement was interrupted."
    assert row.finished_at is not None
    assert not improve_run.end_if_interrupted(row)  # already ended
    assert runs.reserve(pid)  # nothing holds the agent's run slot
    runs.release(pid)


@pytest.mark.parametrize("how", ["cancel", "stop_all"])
async def test_cancelled_run_is_marked_interrupted(app, monkeypatch, how):
    gate = asyncio.Event()  # never set: the run waits in its first test run
    fr = FakeRuns({"a": True, "b": False, "c": True}, gate=gate)
    _c, oid, pid, v2, _fb, _j = await _setup(app, monkeypatch, fr)
    iid = await _start(app, pid, oid, v2)
    for _ in range(100):
        if fr.calls:
            break
        await asyncio.sleep(0.01)
    if how == "cancel":
        assert await improve_run.cancel(pid)
        assert not await improve_run.cancel(pid)  # nothing left to cancel
    else:
        await improve_run.stop_all()
    row = await _done(app, iid)
    assert (row.status, row.error) == ("failed", improve_run.INTERRUPTED)
    assert runs.reserve(pid)
    runs.release(pid)


async def test_run_fails_when_the_template_moved_before_the_candidate(app, monkeypatch):
    gate = asyncio.Event()
    fr = FakeRuns({"a": True, "b": False, "c": True}, {"a": True, "b": True, "c": True}, gate=gate)
    _c, oid, pid, v2, fb, _j = await _setup(app, monkeypatch, fr)
    iid = await _start(app, pid, oid, v2)  # started on the latest template
    for _ in range(100):
        if fr.calls:
            break
        await asyncio.sleep(0.01)
    await _old_stamp(app, v2.build_id)  # the template moved on meanwhile
    gate.set()
    row = await _done(app, iid)
    assert (row.status, row.error) == (
        "failed",
        "Rebuild the agent on the latest template first, then improve it.",
    )
    assert fb.calls == [] and row.candidate_build_id is None


async def test_retry_runs_the_live_build_on_cases_added_since(app, monkeypatch):
    # the live build runs only on the new case (a call with case ids)
    fr = FakeRuns({}, {"a": True, "b": True, "c": True, "d": True}, live_rerun={"d": False})
    c, oid, pid, v2, _fb, judge = await _setup(app, monkeypatch, fr)
    ids = fr.ids
    before = [
        {"caseId": ids["a"], "input": INPUTS["a"], "live": True, "candidate": False,
         "regression": True, "failures": ["reply doesn't contain 'order'"]},
        {"caseId": ids["b"], "input": INPUTS["b"], "live": False, "candidate": True,
         "regression": False, "failures": ["Judge: secret rubric b"]},
        {"caseId": ids["c"], "input": INPUTS["c"], "live": False, "candidate": True,
         "regression": False, "failures": ["reply is empty"]},
    ]  # fmt: skip
    # a case added after attempt 1
    monkeypatch.setitem(INPUTS, "d", "Do you ship to Mars?")
    case = {"example": 0, "input": INPUTS["d"], "checks": [{"kind": "contains", "value": "x"}]}
    r = await c.post(f"/api/projects/{pid}/cases", json={"case": case})
    assert r.status_code == 201, r.text
    ids["d"] = r.json()["id"]
    iid = await _start(
        app, pid, oid, v2,
        attempt=2, new_rules="- old try", sentence="Old.", regressions=1,
        results_ciphertext=seal(before, app.state.settings),
        live_passed=1, live_total=3, candidate_passed=2, candidate_total=3,
    )  # fmt: skip
    row = await _done(app, iid)
    assert row.status == "review", row.error
    assert (fr.base, [ids["d"]]) in fr.calls  # only the new case on the live build
    assert (fr.base, None) not in fr.calls
    assert INPUTS["d"] in judge.calls[0]["messages"][0]["content"]  # failing: the improver sees it
    results = {r["caseId"]: r for r in _results(app, row)}
    assert set(results) == set(ids.values())
    assert (results[ids["d"]]["live"], results[ids["d"]]["candidate"]) == (False, True)
    assert (row.live_passed, row.live_total) == (1, 4)
    assert (row.candidate_passed, row.candidate_total, row.regressions) == (4, 4, 0)


async def test_the_improver_sees_the_agents_tools(app, monkeypatch):
    seen: list = []
    real = improve_run.propose

    async def spy(*a, **kw):
        seen.append(kw.get("tools"))
        return await real(*a, **kw)

    monkeypatch.setattr(improve_run, "propose", spy)
    fr = FakeRuns({"a": True, "b": False, "c": False}, {"a": True, "b": True, "c": True})
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await _start(app, pid, oid, v2)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    await c.aclose()
    assert seen and isinstance(seen[0], list)
