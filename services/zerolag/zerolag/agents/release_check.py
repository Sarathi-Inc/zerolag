"""The release check for a change to the in-process agent runtime (`RUNTIME_VERSION`).

`python -m zerolag.agents.release_check [--yes] [--accept]` runs every deployed native
agent's saved tests again on its deployed build, stores the results (on this runtime) as the
weekly re-run stores its own, and compares each case with the latest stored run of the same
version on another runtime: a case that passed there and fails now is a regression. Each case
is metered like a test run (the owner's gateway and daily cap), so it asks before running
anything unless `--yes`. A deployed agent it can't check (no version for its build, or a run
that failed in any way) is listed as unchecked and the report goes on. It exits 1 on any
regression or unchecked agent unless `--accept`, which records the acceptance in the report
and exits 0.
"""

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select

from zerolag.agents.scope import AgentScope
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.assistant.runtime import unseal
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.generate.runner import CapReached, SearchUnavailable, StartFailed
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import runs
from zerolag.versions.models import AgentVersion, CaseRun, SavedCase

log = logging.getLogger(__name__)


@dataclass
class ReleaseReport:
    agents: int
    cases: int
    regressions: list[tuple[str, str, str]]  # (project id, case id, agent name)
    lines: list[str] = field(default_factory=list)  # the report, per agent and case
    unchecked: list[tuple[str, str]] = field(default_factory=list)  # (project id, sentence)


@dataclass(frozen=True)
class _Agent:
    project_id: str
    owner_id: str
    name: str
    build_id: str
    version_number: int
    cases: int


NO_VERSION = "Its deployed build has no saved version, so its tests can't be run."
UNEXPECTED = "The test run failed unexpectedly."


async def _agents(app: Any) -> tuple[list[_Agent], list[tuple[str, str, str]]]:
    """The deployed native agents with saved cases, oldest project first; and those with
    saved cases that can't be checked (no version for the deployed build): (project id, agent
    name, why). An agent without saved cases has nothing to run and is in neither list."""
    out: list[_Agent] = []
    unchecked: list[tuple[str, str, str]] = []
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(AgentRuntime, Project, AgentVersion.number)
                .join(Project, Project.id == AgentRuntime.project_id)
                .outerjoin(
                    AgentVersion,
                    (AgentVersion.build_id == AgentRuntime.deployed_build_id)
                    & (AgentVersion.project_id == AgentRuntime.project_id),
                )
                .where(AgentRuntime.deployed_status == "running")
                .order_by(Project.created_at, Project.id)
            )
        ).all()
        for rt, project, number in rows:
            if rt.deployed_container != AgentScope(project.id, "deployed").name():
                continue  # a container (task agent, or not yet moved inside)
            n = await db.scalar(
                select(func.count())
                .select_from(SavedCase)
                .where(SavedCase.project_id == project.id)
            )
            if not n:
                continue  # no saved cases: nothing to run, versioned or not
            if number is None or not rt.deployed_build_id:
                unchecked.append((project.id, project.title, NO_VERSION))
                continue
            out.append(
                _Agent(project.id, project.owner_id, project.title, rt.deployed_build_id, number, n)
            )
        await db.commit()
    return out, unchecked


async def _before(app: Any, agent: _Agent) -> dict[str, bool]:
    """{case id: passed} from the latest finished run of the version on another runtime
    (a container-era run records none); empty when there is none or it can't be opened."""
    async with app.state.sessionmaker() as db:
        run = await db.scalar(
            select(CaseRun)
            .where(
                CaseRun.project_id == agent.project_id,
                CaseRun.version_number == agent.version_number,
                CaseRun.status == "done",
                CaseRun.results_json.is_not(None),
                or_(CaseRun.runtime_version.is_(None), CaseRun.runtime_version != RUNTIME_VERSION),
            )
            .order_by(CaseRun.finished_at.desc(), CaseRun.created_at.desc())
            .limit(1)
        )
        await db.commit()
    if run is None or run.results_json is None:
        return {}
    try:
        results = unseal(run.results_json, app.state.settings)
    except (ConnectionsError, ValueError):
        return {}
    if not isinstance(results, list):
        return {}
    return {
        str(r["caseId"]): bool(r.get("passed"))
        for r in results
        if isinstance(r, dict) and r.get("caseId")
    }


def _verdict(passed: bool, before: bool | None) -> str:
    now = "passed" if passed else "failed"
    if before is None:
        return f"{now} (no earlier run to compare)"
    was = "passed" if before else "failed"
    if before and not passed:
        return f"REGRESSION: {now}, passed on the earlier runtime"
    return f"{now} (was {was})"


@dataclass(frozen=True)
class _Survey:
    agents: list[_Agent]
    cases: int
    unchecked: list[tuple[str, str, str]]  # (project id, agent name, why)


async def _surveyed(app: Any) -> _Survey:
    agents, unchecked = await _agents(app)
    return _Survey(agents, sum(a.cases for a in agents), unchecked)


async def _check_one(app: Any, agent: _Agent, report: ReleaseReport) -> None:
    before = await _before(app, agent)
    results = await runs.run_saved(app, agent.project_id, agent.owner_id, agent.build_id)
    await runs.store_run(app, agent.project_id, agent.owner_id, agent.version_number, results)
    for r in results:
        case_id = str(r.get("caseId"))
        passed = bool(r.get("passed"))
        was = before.get(case_id)
        report.lines.append(f"  case {case_id}: {_verdict(passed, was)}")
        if was and not passed:
            report.regressions.append((agent.project_id, case_id, agent.name))


async def check(app: Any, *, accept: bool = False, survey: _Survey | None = None) -> ReleaseReport:
    """Run and compare every deployed native agent's saved tests (see the module). An agent
    that can't be checked (no version, or its run failed in any way) is listed as unchecked
    and the report goes on. With `accept`, the regressions and unchecked agents found are
    recorded as accepted in the report's lines."""
    if survey is None:
        survey = await _surveyed(app)
    report = ReleaseReport(agents=len(survey.agents), cases=survey.cases, regressions=[])
    for project_id, name, why in survey.unchecked:
        report.unchecked.append((project_id, why))
        report.lines.append(f"{name} ({project_id}): unchecked: {why}")
    for agent in survey.agents:
        report.lines.append(f"{agent.name} ({agent.project_id}), v{agent.version_number}:")
        mark = len(report.lines)
        try:
            await _check_one(app, agent, report)
        except (
            CapReached,
            StartFailed,
            SearchUnavailable,
            ConnectionsError,
            TimeoutError,
        ) as e:
            _unchecked(report, agent, mark, str(e) or runs.FAILED, e)
        except Exception as e:  # noqa: BLE001 - one agent never stops the report
            _unchecked(report, agent, mark, UNEXPECTED, e)
    if report.regressions:
        report.lines.append(
            f"{len(report.regressions)} regression(s) on runtime {RUNTIME_VERSION}."
        )
        if accept:
            report.lines.append(
                f"Accepted: the regressions above were accepted for runtime {RUNTIME_VERSION}."
            )
    else:
        report.lines.append(f"No regressions on runtime {RUNTIME_VERSION}.")
    if report.unchecked:
        report.lines.append(
            f"{len(report.unchecked)} agent(s) couldn't be checked on runtime {RUNTIME_VERSION}."
        )
        if accept:
            report.lines.append(
                "Accepted: the agents above that couldn't be checked were accepted for runtime "
                f"{RUNTIME_VERSION}."
            )
    return report


def _unchecked(
    report: ReleaseReport, agent: _Agent, mark: int, sentence: str, error: BaseException
) -> None:
    """List `agent` as unchecked (its case lines so far dropped; its regressions too: they
    weren't stored). Only the error's type is logged: its text may carry addresses or keys."""
    log.warning("the release check couldn't check %s: %s", agent.project_id, type(error).__name__)
    del report.lines[mark:]
    report.regressions[:] = [r for r in report.regressions if r[0] != agent.project_id]
    report.unchecked.append((agent.project_id, sentence))
    report.lines.append(f"  couldn't run its saved tests: {sentence}")


async def run(
    app: Any,
    *,
    yes: bool,
    accept: bool,
    ask: Callable[[str], str] = input,
    out: Callable[..., None] = print,
) -> int:
    """The command: say what it will spend, ask (unless `yes`), check, report; the exit code
    (1 on a regression or an agent that couldn't be checked, unless `accept`)."""
    survey = await _surveyed(app)
    agents, cases = survey.agents, survey.cases
    out(
        f"Release check for runtime {RUNTIME_VERSION}: {len(agents)} agent"
        f"{'' if len(agents) == 1 else 's'} deployed inside Zerolag with {cases} saved test "
        f"case{'' if cases == 1 else 's'}. Each case is metered like a test run, on its "
        "owner's account and daily limit."
    )
    if not agents and not survey.unchecked:
        out("Nothing to check.")
        return 0
    if agents and not yes and ask("Run them? [y/N] ").strip().lower() not in ("y", "yes"):
        out("Stopped: nothing was run.")
        return 1
    report = await check(app, accept=accept, survey=survey)
    for line in report.lines:
        out(line)
    if (report.unchecked or report.regressions) and not accept:
        return 1
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m zerolag.agents.release_check",
        description="Run every deployed native agent's saved tests on this runtime and "
        "compare them with the last run on another runtime.",
    )
    parser.add_argument("--yes", action="store_true", help="don't ask before spending")
    parser.add_argument("--accept", action="store_true", help="accept the regressions found")
    return parser.parse_args(argv)


async def _main(args: argparse.Namespace) -> int:
    from zerolag.app import create_app
    from zerolag.config import Settings

    # No lifespan: the API's startup work (recoveries, reapers, schedules) stays the API's.
    app = create_app(Settings())
    try:
        return await run(app, yes=args.yes, accept=args.accept)
    finally:
        for close in app.state.owned:
            try:
                await close()
            except Exception:
                log.warning("could not close a client", exc_info=True)
        await app.state.engine.dispose()
        await app.state.upstream.aclose()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    return asyncio.run(_main(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
