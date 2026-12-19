"""The Level 8 loop's own evals: `python -m zerolag.evals.loop [--case ID] [--max-usd 0.50]`.

Real model calls through Zerolag's gateway (about $3–5 a run). Like the builder evals, it uses
its own database (ZEROLAG_EVAL_DATABASE_URL, default `zerolag_eval`), recreates its tables, and
refuses the dev database.

Each case (`evals/loop_cases.yaml`) sets up an agent with a known problem, adds the owner's
corrections as fixes waiting on its Learn cases, starts an improvement with trigger `fixes`, and
scores the proposal: the Learn cases that failed are fixed, no Learn or Hidden case broke, every
Core case passed 3 of 3, the gate passed, and it spent under `--max-usd`. A case expecting a
builder request passes when the improvement ends with one. AI employees replay in-process; chat
agents need `ZEROLAG_DOCKER=1` and are skipped (and reported) otherwise.

Exit codes: 0 every case ran and passed, 1 otherwise, 2 it stopped before running any case
(unknown case id, or the dev database)."""

import argparse
import asyncio
import json
import logging
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from zerolag.evals.driver import check_eval_url
from zerolag.evals.run import RESULTS_DIR, SERVICE_ROOT, prepare_database

DEFAULT_CASES = SERVICE_ROOT / "evals" / "loop_cases.yaml"
DEFAULT_EVAL_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_eval"
DEFAULT_MAX_USD = Decimal("0.50")
CASE_TIMEOUT_S = 30 * 60
SMALL_MODEL = "anthropic/claude-haiku-5-5"  # the small-tier default for chat agents
DAILY_CAP = Decimal("10.00")  # the eval owner's cap: a case stops long before it

__all__ = ["check_eval_url"]  # re-exported: the runner refuses the dev database


class CaseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1)
    checks: list[dict[str, Any]] = Field(min_length=1)
    correction: str | None = None


class LoopCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    kind: Literal["employee", "chat"]
    expect: Literal["fix", "builder_request"] = "fix"
    problem: str
    name: str
    goals: list[str] = Field(default_factory=lambda: ["Help the person"])
    job: str = ""
    instructions: str = Field(min_length=1)
    rules: str = ""
    learn: list[CaseSpec] = Field(min_length=1)
    hidden: list[CaseSpec] = Field(min_length=1)
    core: list[CaseSpec] = Field(min_length=1)


def _check_shapes(case: LoopCase) -> None:
    """Every test is a valid saved case for its kind of agent."""
    from zerolag.employees.cases import EmployeeCase
    from zerolag.generate.cases import Case

    for spec in case.learn + case.hidden + case.core:
        raw = {"input": spec.input, "checks": spec.checks}
        if case.kind == "employee":
            EmployeeCase.model_validate(raw)
        else:
            Case.model_validate({"example": 0, **raw})


def load_cases(path: Path) -> list[LoopCase]:
    """The case file, validated; ValueError with the reason otherwise."""
    try:
        raw = yaml.safe_load(path.read_text())
        cases = [LoopCase.model_validate(c) for c in raw or []]
        for c in cases:
            _check_shapes(c)
    except (ValidationError, yaml.YAMLError, TypeError) as e:
        raise ValueError(f"{path.name}: {e}") from None
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: case ids repeat")
    return cases


@dataclass
class LoopOutcome:
    status: str  # the improvement's status, or "error" / "skipped"
    error: str | None
    builder_request: str | None
    gate_passed: bool | None
    gate_rule: str | None
    entries: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: Decimal = Decimal(0)


def _pool(e: dict[str, Any]) -> str:
    return str(e.get("pool") or "learn")


def score(case: LoopCase, o: LoopOutcome, max_usd: Decimal) -> list[str]:
    """What went wrong, as short sentences; [] when the case passed."""
    fails: list[str] = []
    if case.expect == "builder_request":
        if o.status != "failed" or not o.builder_request:
            fails.append(f"it didn't end with a builder request ({o.status})")
    elif o.status != "review":
        fails.append(f"it ended {o.status}: {o.error}")
    else:
        learn = [e for e in o.entries if _pool(e) == "learn"]
        failing = [e for e in learn if not e.get("live")]
        if not failing:
            fails.append("no Learn case failed on the live version")
        else:
            unfixed = [e for e in failing if not e.get("candidate")]
            if unfixed:
                fails.append(f"{len(unfixed)} of {len(failing)} failing Learn cases not fixed")
        broke = [e for e in o.entries if _pool(e) in ("learn", "hidden") and e.get("regression")]
        if broke:
            fails.append(f"{len(broke)} Learn or Hidden cases broke")
        core = [e for e in o.entries if _pool(e) == "core"]
        shaky = [e for e in core if e.get("coreRuns") != [True, True, True]]
        if shaky:
            fails.append(
                f"{len(shaky)} core case{'' if len(shaky) == 1 else 's'} didn't pass 3 of 3"
            )
        if not o.gate_passed:
            fails.append(f"the gate failed: {o.gate_rule}")
    if o.cost_usd > max_usd:
        fails.append(f"spent ${o.cost_usd:.2f}, over ${max_usd:.2f}")
    return fails


def exit_code(results: list[list[str]], skipped: int) -> int:
    """0 only when every case ran and passed."""
    return 0 if skipped == 0 and all(not f for f in results) else 1


# --- running a case -----------------------------------------------------------------------------


def _saved(case: LoopCase, spec: CaseSpec) -> dict[str, Any]:
    raw: dict[str, Any] = {"input": spec.input, "checks": spec.checks}
    return raw if case.kind == "employee" else {"example": 0, **raw}


async def _owner(app: Any, case: LoopCase) -> str:
    from zerolag.accounts.models import User
    from zerolag.orgs.service import create_personal_org

    async with app.state.sessionmaker() as s:
        user = User(
            email=f"loop-{case.id}-{secrets.token_hex(3)}@example.invalid",
            password_hash="x",
            daily_cap_usd=DAILY_CAP,
        )
        s.add(user)
        await s.flush()
        await create_personal_org(s, user)
        await s.commit()
        return user.id


async def _employee(app: Any, case: LoopCase, owner_id: str) -> str:
    from zerolag.builder.models import PrdVersion, Project
    from zerolag.employees.identity import activate
    from zerolag.employees.plan import EmployeePlan
    from zerolag.versions import store as versions_store

    plan = EmployeePlan.model_validate(
        {
            "role": {"name": case.name, "goals": case.goals, "instructions": case.instructions},
            "approvals": "Anything it sends waits for my approval.",
        }
    ).model_dump(mode="json", by_alias=True)
    async with app.state.sessionmaker() as s:
        project = Project(owner_id=owner_id, title=case.name, prompt="", status="ready")
        s.add(project)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner_id,
                version=1,
                data={"template": "employee", "employee": plan},
            )
        )
        await s.flush()
        await activate(s, project, 1)
        if case.rules:
            version = await versions_store.current_version(s, project.id)
            assert version is not None
            version.rules = case.rules
        await s.commit()
        return project.id


# A built chat agent's plan needs a rule and 3 examples: plain ones that leave the problem in.
PLAN_RULES = ["Stay polite"]
PLAN_CHECK = "answers the customer"
EXAMPLE_MAX_WORDS = 400  # the build's own example checks: lenient, so the candidate builds


def _examples(case: LoopCase) -> list[str]:
    inputs = [s.input for s in case.core] + ["Hello!"]
    return inputs[:3] + ["Hello!"] * (3 - len(inputs[:3]))


def _prd(case: LoopCase) -> dict[str, Any]:
    return {
        "name": case.name,
        "job": case.job or case.problem,
        "template": "chat",
        "input": "A customer's message",
        "output": "A reply to the customer",
        "rules": PLAN_RULES,
        "outOfScope": [],
        "tone": "Friendly",
        "examples": [{"input": i, "checks": [PLAN_CHECK]} for i in _examples(case)],
        "complexity": {"userFacing": True},
        "modelTier": {"tier": "small", "reason": "short replies", "modelId": SMALL_MODEL},
        "version": 2,
    }


def _cases_yaml(case: LoopCase) -> str:
    """The build's own example cases (`tests/cases.yaml`)."""
    return yaml.safe_dump(
        [
            {
                "example": n,
                "input": i,
                "checks": [{"kind": "max_words", "value": EXAMPLE_MAX_WORDS}],
            }
            for n, i in enumerate(_examples(case))
        ]
    )


async def _chat(app: Any, case: LoopCase, owner_id: str) -> str:
    from zerolag.builder.models import PrdVersion, Project
    from zerolag.builder.prd import PrdView
    from zerolag.generate.models import Build, BuildFile
    from zerolag.generate.rules import join_rules
    from zerolag.generate.templates import render
    from zerolag.versions import store as versions_store

    prd = PrdView.model_validate(_prd(case))
    example = _cases_yaml(case)
    prompt = join_rules(case.instructions.strip() + "\n", case.rules)
    files = render(prd, {"prompt.md": prompt, "tests/cases.yaml": example})
    async with app.state.sessionmaker() as s:
        project = Project(owner_id=owner_id, title=case.name, prompt=case.problem, status="ready")
        s.add(project)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner_id,
                version=1,
                data=prd.model_dump(by_alias=True, mode="json"),
            )
        )
        build = Build(project_id=project.id, owner_id=owner_id, prd_version=1, status="ready")
        s.add(build)
        await s.flush()
        s.add_all(BuildFile(build_id=build.id, path=p, content=c) for p, c in files.items())
        await s.flush()
        await versions_store.add_version(
            s, build, "plan", app.state.settings, "Built for the loop evals.", copy_cases=False
        )
        await s.commit()
        return project.id


async def _tests(app: Any, case: LoopCase, project_id: str, owner_id: str) -> None:
    """The saved tests in their pools, and the owner's corrections as fixes waiting."""
    from zerolag.autonomy import store as autonomy_store
    from zerolag.feedback import store as feedback_store
    from zerolag.feedback.models import FeedbackItem
    from zerolag.versions import cases as saved

    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        await autonomy_store.ensure_row(s, project_id, owner_id)
        for pool, specs in (("learn", case.learn), ("hidden", case.hidden), ("core", case.core)):
            for i, spec in enumerate(specs):
                row = await saved.add_case(
                    s, settings, project_id, owner_id, "owner", _saved(case, spec), pool
                )
                if spec.correction:
                    s.add(
                        FeedbackItem(
                            project_id=project_id,
                            owner_id=owner_id,
                            source="owner",
                            run_id=f"loop_{pool}_{i}",
                            rating="down",
                            content_ciphertext=feedback_store.seal_content(
                                {"correction": spec.correction}, settings
                            ),
                            status="case_added",
                            case_id=row.id,
                        )
                    )
        await s.commit()


async def _spent(app: Any, owner_id: str) -> Decimal:
    from zerolag.proxy.metering import UsageEvent

    async with app.state.sessionmaker() as s:
        total = await s.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
                UsageEvent.owner_id == owner_id
            )
        )
    return Decimal(total)


async def wait_for_improvement(
    project_id: str, improvement_id: str, timeout: float, poll: float = 0.5
) -> None:
    """Wait for this case's own improvement, its run and then its decision, without awaiting
    the tasks themselves. `improve_run.wait_idle()` gathers every improvement in the process,
    so with cases running side by side one case's timeout would cancel the others' runs.
    Raises TimeoutError and cancels nothing."""
    from zerolag.improve import run as improve_run

    end = time.monotonic() + timeout
    while project_id in improve_run._tasks or improve_run.deciding(improvement_id):
        if time.monotonic() >= end:
            raise TimeoutError(f"the improvement didn't finish in {timeout:.0f} s")
        await asyncio.sleep(poll)


async def run_case(app: Any, case: LoopCase) -> LoopOutcome:
    """One fresh owner and agent; never raises (a failure is an `error` outcome)."""
    from zerolag.feedback import store as feedback_store
    from zerolag.improve import start as improve_start
    from zerolag.improve.models import Improvement

    owner_id: str | None = None
    try:
        owner_id = await _owner(app, case)
        maker = _employee if case.kind == "employee" else _chat
        project_id = await maker(app, case, owner_id)
        await _tests(app, case, project_id, owner_id)
        row = await improve_start.start(app, project_id, "fixes")
        await wait_for_improvement(project_id, row.id, CASE_TIMEOUT_S)
        async with app.state.sessionmaker() as s:
            done = await s.get(Improvement, row.id)
            assert done is not None
            entries = (
                feedback_store.open_sealed(done.results_ciphertext, app.state.settings)
                if done.results_ciphertext
                else []
            )
            outcome = LoopOutcome(
                status=done.status,
                error=done.error,
                builder_request=done.builder_request,
                gate_passed=done.gate_passed,
                gate_rule=done.gate_rule,
                entries=entries if isinstance(entries, list) else [],
            )
        outcome.cost_usd = await _spent(app, owner_id)
        return outcome
    except Exception as exc:  # one broken case must not stop the run
        logging.getLogger(__name__).exception("loop eval case %s failed", case.id)
        cost = await _spent(app, owner_id) if owner_id else Decimal(0)
        return LoopOutcome(
            status="error",
            error=type(exc).__name__ + ": " + str(exc)[:300],
            builder_request=None,
            gate_passed=None,
            gate_rule=None,
            cost_usd=cost,
        )


# --- the command --------------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m zerolag.evals.loop",
        description="Run the Level 8 loop's evals against real models (costs money). Exit codes: "
        "0 every case ran and passed, 1 otherwise, 2 stopped before any case ran.",
    )
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="case file (YAML)")
    p.add_argument("--case", action="append", default=[], help="a case id to run (repeatable)")
    p.add_argument("--max-usd", type=Decimal, default=DEFAULT_MAX_USD, help="spend per case")
    p.add_argument("--concurrency", type=int, default=4, help="cases run at once (default 4)")
    return p.parse_args(argv)


async def run_cases[C, R](
    cases: list[C], one: Callable[[C], Awaitable[R]], concurrency: int
) -> list[R]:
    """Run `one` over the cases, at most `concurrency` at once (below 1 acts as 1), and return
    the results in case order. Safe for loop cases: each makes its own owner and agent."""
    gate = asyncio.Semaphore(max(1, concurrency))

    async def gated(case: C) -> R:
        async with gate:
            return await one(case)

    return list(await asyncio.gather(*(gated(c) for c in cases)))


def _entry_view(e: dict[str, Any]) -> dict[str, Any]:
    keep = ("pool", "live", "candidate", "regression", "coreRuns", "failures")
    return {k: e.get(k) for k in keep}


async def run(args: argparse.Namespace) -> int:
    from zerolag.app import create_app
    from zerolag.config import Settings
    from zerolag.generate.build import stop_builds

    try:
        cases = load_cases(args.cases)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if args.case:
        unknown = sorted(set(args.case) - {c.id for c in cases})
        if unknown:
            print(f"unknown case id: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.id in args.case]
    url = os.environ.get("ZEROLAG_EVAL_DATABASE_URL", DEFAULT_EVAL_URL)
    try:
        check_eval_url(url)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    await prepare_database(url)
    settings = Settings(database_url=url, pools_on_plan=False, rebuild_check_on_build=False)
    app = create_app(settings, upstream=None)
    docker = os.environ.get("ZEROLAG_DOCKER") == "1"
    results: list[tuple[LoopCase, LoopOutcome | None, list[str]]] = []

    async def one(case: LoopCase) -> tuple[LoopCase, LoopOutcome | None, list[str]]:
        if case.kind == "chat" and not docker:
            print(f"SKIP {case.id}: chat agents need ZEROLAG_DOCKER=1", flush=True)
            return case, None, []
        outcome = await run_case(app, case)
        fails = score(case, outcome, args.max_usd)
        line = "PASS" if not fails else "FAIL"
        detail = "" if not fails else ": " + "; ".join(fails)
        print(f"{line} {case.id} (${outcome.cost_usd:.4f}){detail}", flush=True)
        return case, outcome, fails

    try:
        # Cases run side by side: each has its own owner and agent, and its own spend cap.
        results = await run_cases(cases, one, args.concurrency)
    finally:
        await stop_builds()
        await app.state.engine.dispose()
        await app.state.upstream.aclose()

    ran = [(c, o, f) for c, o, f in results if o is not None]
    skipped = len(results) - len(ran)
    cost = sum((o.cost_usd for _, o, _ in ran), Decimal(0))
    passed = sum(1 for _, _, f in ran if not f)
    print(f"passed {passed}/{len(results)}, skipped {skipped}, cost ${cost:.4f}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"{stamp}-loop.json"
    out.write_text(
        json.dumps(
            {
                "cost_usd": str(cost),
                "passed": passed,
                "total": len(results),
                "skipped": skipped,
                "cases": [
                    {
                        "id": c.id,
                        "skipped": o is None,
                        "failures": f,
                        "outcome": None
                        if o is None
                        else {
                            **{k: v for k, v in asdict(o).items() if k != "entries"},
                            "cost_usd": str(o.cost_usd),
                            "entries": [_entry_view(e) for e in o.entries],
                        },
                    }
                    for c, o, f in results
                ],
            },
            indent=2,
            default=str,
        )
    )
    print(f"results: {out}")
    return exit_code([f for _, _, f in ran], skipped)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
