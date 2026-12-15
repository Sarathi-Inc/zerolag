"""Level 8 plan 3, Task 9: the loop's own evals: the case file loads, and outcomes are scored
(no model calls here)."""

from decimal import Decimal

import pytest

from zerolag.evals import loop
from zerolag.evals.loop import LoopOutcome, exit_code, load_cases, score


def _entry(pool: str, live: bool, candidate: bool, **over) -> dict:
    e = {"caseId": "x", "pool": pool, "live": live, "candidate": candidate, "regression": False}
    if pool == "core":
        e["coreRuns"] = [candidate] * 3
    return {**e, **over}


def _good(**over) -> LoopOutcome:
    o = LoopOutcome(
        status="review",
        error=None,
        builder_request=None,
        gate_passed=True,
        gate_rule=None,
        entries=[
            _entry("learn", False, True),
            _entry("learn", False, True),
            _entry("hidden", True, True),
            _entry("core", True, True),
        ],
        cost_usd=Decimal("0.12"),
    )
    for k, v in over.items():
        setattr(o, k, v)
    return o


def test_the_case_file_has_the_seven_cases():
    cases = load_cases(loop.DEFAULT_CASES)
    assert len(cases) == 7
    kinds = [(c.kind, c.expect) for c in cases]
    assert kinds.count(("employee", "fix")) == 4
    assert kinds.count(("chat", "fix")) == 2
    assert next(c for c in cases if c.expect == "builder_request").kind == "employee"
    assert len({c.id for c in cases}) == 7
    for c in cases:
        assert c.learn and c.hidden and c.core, c.id
        for spec in c.learn:
            assert spec.correction, c.id  # the owner's correction, as a fix waiting


def test_a_case_file_with_a_bad_case_is_refused(tmp_path):
    bad = tmp_path / "cases.yaml"
    bad.write_text(
        "- id: x\n  kind: employee\n  problem: p\n  name: N\n  instructions: i\n"
        "  learn: [{input: hi, checks: [{kind: nope}], correction: c}]\n"
        "  hidden: [{input: hi, checks: [{kind: contains, value: a}]}]\n"
        "  core: [{input: hi, checks: [{kind: contains, value: a}]}]\n"
    )
    with pytest.raises(ValueError):
        load_cases(bad)


def test_a_fixed_problem_passes():
    case = load_cases(loop.DEFAULT_CASES)[0]
    assert score(case, _good(), Decimal("0.50")) == []


def test_each_failure_is_named():
    case = load_cases(loop.DEFAULT_CASES)[0]
    limit = Decimal("0.50")
    unfixed = _good(entries=[_entry("learn", False, True), _entry("learn", False, False)])
    assert score(case, unfixed, limit) == ["1 of 2 failing Learn cases not fixed"]
    nothing_failing = _good(entries=[_entry("learn", True, True), _entry("core", True, True)])
    assert score(case, nothing_failing, limit) == ["no Learn case failed on the live version"]
    broke = _good(
        entries=[
            _entry("learn", False, True),
            _entry("hidden", True, False, regression=True),
            _entry("learn", True, False, regression=True),
        ]
    )
    assert score(case, broke, limit) == ["2 Learn or Hidden cases broke"]
    core = _good(
        entries=[
            _entry("learn", False, True),
            _entry("core", True, True, coreRuns=[True, False, True]),
        ]
    )
    assert score(case, core, limit) == ["1 core case didn't pass 3 of 3"]
    gate = _good(gate_passed=False, gate_rule="quality")
    assert score(case, gate, limit) == ["the gate failed: quality"]
    pricey = _good(cost_usd=Decimal("0.61"))
    assert score(case, pricey, limit) == ["spent $0.61, over $0.50"]
    failed = _good(status="failed", error="The improver couldn't be reached. Try again.")
    assert score(case, failed, limit) == [
        "it ended failed: The improver couldn't be reached. Try again."
    ]


def test_the_builder_request_case_passes_only_with_a_request():
    case = next(c for c in load_cases(loop.DEFAULT_CASES) if c.expect == "builder_request")
    limit = Decimal("0.50")
    asked = _good(status="failed", builder_request="It needs a parcel tracking tool.")
    assert score(case, asked, limit) == []
    assert score(case, _good(), limit) == ["it didn't end with a builder request (review)"]


def test_exit_code_needs_every_case_to_run_and_pass():
    assert exit_code([[], []], skipped=0) == 0
    assert exit_code([[], ["x"]], skipped=0) == 1
    assert exit_code([[]], skipped=1) == 1  # a skipped case hasn't passed


def test_the_runner_refuses_the_dev_database():
    with pytest.raises(ValueError):
        loop.check_eval_url("postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag")


def test_chat_cases_make_a_plan_that_builds():
    # found by the first run: the plan needs a rule and 3 examples
    from zerolag.builder.prd import PrdView
    from zerolag.generate import checks
    from zerolag.generate.templates import render

    for case in [c for c in load_cases(loop.DEFAULT_CASES) if c.kind == "chat"]:
        prd = PrdView.model_validate(loop._prd(case))
        files = render(
            prd, {"prompt.md": case.instructions, "tests/cases.yaml": loop._cases_yaml(case)}
        )
        assert all(r.passed for r in checks.static(prd, files)), case.id


def test_concurrency_defaults_to_4():
    assert loop.parse_args([]).concurrency == 4


async def test_run_cases_keeps_case_order_and_limits_concurrency():
    import asyncio

    running = 0
    most = 0
    delays = {"a": 0.05, "b": 0.01, "c": 0.03}

    async def one(case_id: str) -> str:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(delays[case_id])
        running -= 1
        return case_id.upper()

    assert await loop.run_cases(["a", "b", "c"], one, 2) == ["A", "B", "C"]
    assert most == 2


async def test_run_cases_below_1_runs_one_at_a_time():
    import asyncio

    running = 0
    most = 0

    async def one(case_id: str) -> str:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return case_id

    assert await loop.run_cases(["a", "b"], one, 0) == ["a", "b"]
    assert most == 1


async def test_a_case_waits_only_for_its_own_improvement(monkeypatch):
    import asyncio

    from zerolag.improve import run as improve_run

    mine = asyncio.create_task(asyncio.sleep(0.05))
    other = asyncio.create_task(asyncio.sleep(5))
    monkeypatch.setattr(improve_run, "_tasks", {"prj_mine": mine, "prj_other": other})
    monkeypatch.setattr(improve_run, "_deciding_ids", set())

    async def drop_when_done():
        await mine
        improve_run._tasks.pop("prj_mine", None)

    asyncio.create_task(drop_when_done())
    await asyncio.wait_for(loop.wait_for_improvement("prj_mine", "imp_mine", 2.0, poll=0.01), 1.0)
    assert not other.done()  # another case's improvement still runs
    other.cancel()


async def test_a_case_timeout_never_cancels_other_improvements(monkeypatch):
    import asyncio

    from zerolag.improve import run as improve_run

    mine = asyncio.create_task(asyncio.sleep(5))
    other = asyncio.create_task(asyncio.sleep(5))
    monkeypatch.setattr(improve_run, "_tasks", {"prj_mine": mine, "prj_other": other})
    monkeypatch.setattr(improve_run, "_deciding_ids", set())
    with pytest.raises(TimeoutError):
        await loop.wait_for_improvement("prj_mine", "imp_mine", 0.05, poll=0.01)
    assert not mine.cancelled() and not other.cancelled()
    mine.cancel()
    other.cancel()


async def test_a_case_also_waits_while_its_proposal_is_decided(monkeypatch):
    import asyncio

    from zerolag.improve import run as improve_run

    monkeypatch.setattr(improve_run, "_tasks", {})
    monkeypatch.setattr(improve_run, "_deciding_ids", {"imp_mine"})

    async def decided():
        await asyncio.sleep(0.05)
        improve_run._deciding_ids.discard("imp_mine")

    t = asyncio.create_task(decided())
    await loop.wait_for_improvement("prj_mine", "imp_mine", 2.0, poll=0.01)
    assert t.done()
