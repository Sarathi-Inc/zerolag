"""The build: after approval, the builder model writes the agent's two slots, then checks
1-6 run; failures go back to the model for up to 3 fix rounds.

A build runs as a background task (`asyncio.create_task`), not tied to the request that
started it, in short DB sessions of its own. Its stages and per-case results are persisted
after every change, so a reload sees live progress. One build per project at a time in
this process; on startup, builds left `building` by a restart are marked failed.

The model writes data only: `prompt.md` and `tests/cases.yaml`. Everything else is
rendered from the template and the PRD, and every check's status is computed here.
"""

import asyncio
import copy
import dataclasses
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any

import anthropic
import yaml
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.builder.client import builder_client, helper_refusal
from zerolag.builder.loop import ERROR_MESSAGE, _request_extras, _tool_result
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.prd import PrdView
from zerolag.builder.prompt import generation_prompt
from zerolag.employees.plan import never_employee
from zerolag.generate import checks, templates
from zerolag.generate.cases import (
    Case,
    CitesDocument,
    TaskCase,
    is_knowledge_case,
    parse_cases,
)
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import join_rules, rules_block, split_rules

STANDALONE_PREFIX = ".standalone/"  # see runtime/images.py
from zerolag.generate.runner import (
    CapReached,
    CaseResult,
    SearchUnavailable,
    StartFailed,
    run_cases,
)
from zerolag.generate.task_runner import _shown as _task_shown
from zerolag.generate.task_runner import run_task_cases
from zerolag.knowledge.plan import connect_plan, has_ready_documents
from zerolag.proxy.limits import for_coeditor, limit_message
from zerolag.proxy.tokens import (
    BUILDER_TOKEN_TTL,
    TASK_BUILD_TOKEN_TTL,
    ModelToken,
    run_acting_for,
)
from zerolag.skills import library as skills_library
from zerolag.skills.library import SkillDoc
from zerolag.versions.models import AgentVersion
from zerolag.versions.store import add_version, current_build, current_version, plan_summary

log = logging.getLogger(__name__)

STAGE_NAMES = (
    "Writing the agent's instructions",
    "Writing test cases",
    "Checking the package",
    "Starting the agent",
    "Running test cases",
    "Ready",
)
WRITE_PROMPT, WRITE_CASES, CHECK, START, RUN, READY = range(6)

BUILDING_MESSAGE = "Zerolag is already building this agent."
CANDIDATE_MESSAGE = (
    "An improvement is being tested for this agent. Wait for it to finish or discard it."
)
TEMPLATE_FIRST_MESSAGE = "Rebuild the agent on the latest template first, then improve it."
NOT_REBUILDABLE_MESSAGE = "This agent can't be rebuilt until its plan is approved."
INTERRUPTED_MESSAGE = "The build was interrupted — try again."
TIMEOUT_MESSAGE = "The build took too long — try again."
CASES_FAIL_MESSAGE = "Some test cases still fail."
CHECKS_FAIL_MESSAGE = "The agent didn't pass its checks."
GAVE_UP_MESSAGE = "Zerolag couldn't finish building this agent — try again."
SLOT_PATH_MESSAGE = "You can only write prompt.md and tests/cases.yaml."
LATEST_TEMPLATE_MESSAGE = "This agent is already on the latest template."
MAJOR_BUMP_WARNING = "Tasks still running will be stopped."
REBUILD_STATES = ("build_failed", "ready", "approved")  # approved: a plan approved pre-builds

MAX_FIX_ROUNDS = 3
MAX_CALLS = 12
MAX_TOKENS = 8000
# One builder token serves the whole build, and the gateway refuses a builder token older
# than BUILDER_TOKEN_TTL, so the build must time out first (the token is issued after the
# timeout starts).
BUILD_TIMEOUT = 15 * 60.0
assert BUILD_TIMEOUT <= BUILDER_TOKEN_TTL.total_seconds()
# A `task` (long-running) agent's build: its cases run whole tasks, with a restart. Its
# tokens are long_running, which gives them the longer TTL.
TASK_BUILD_TIMEOUT = 30 * 60.0
assert TASK_BUILD_TIMEOUT <= TASK_BUILD_TOKEN_TTL.total_seconds()
START_TEXT = "Build the agent from the approved plan."
NUDGE_TEXT = "Write both files with write_slot, then call report_done."
_SKIPPED = "Not run: report_done already ran in this turn."

GENERATION_TOOLS: list[dict[str, Any]] = [
    {
        "name": "write_slot",
        "description": (
            "Write one of the agent's two files, replacing what was there: prompt.md (the "
            "agent's instructions) or tests/cases.yaml (its test cases)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "enum": list(templates.SLOT_PATHS)},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "report_done",
        "description": (
            "Call when both files are written. Zerolag checks the package, starts the agent "
            "and runs every test case; failures come back for you to fix."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

# Strong refs to running build tasks (the event loop holds only weak ones), and the
# projects with a build running in this process.
_tasks: set[asyncio.Task[None]] = set()
_running: set[str] = set()
_candidates: set[str] = set()  # the projects in `_running` whose build is a candidate


def build_timeout(template: str) -> float:
    """Seconds a build of an agent with `template` may take."""
    return TASK_BUILD_TIMEOUT if never_employee(template) == "task" else BUILD_TIMEOUT


class BuildConflict(Exception):
    """A build can't start. `str(exc)` is a plain sentence for the person."""


class _Stop(Exception):
    """Ends the build as failed with a plain message."""


def build_running(project_id: str) -> bool:
    return project_id in _running


def busy_message(project_id: str) -> str:
    """What to answer when the project's build slot is taken: a hidden improvement candidate
    shows nowhere as building, so it gets its own sentence."""
    return CANDIDATE_MESSAGE if project_id in _candidates else BUILDING_MESSAGE


def initial_stages() -> list[dict[str, str]]:
    return [
        {"name": n, "status": "in_progress" if i == 0 else "waiting"}
        for i, n in enumerate(STAGE_NAMES)
    ]


def summary(build: Build | None) -> dict[str, Any] | None:
    """The Draft's `build`: the latest build's status, stages, cases and error."""
    if build is None:
        return None
    return {
        "status": build.status,
        "stages": build.stages,
        "cases": build.cases,
        "checks": build.checks,
        "error": build.error,
    }


def _major(version: str) -> str:
    return version.partition(".")[0]


async def _stored_files(db: AsyncSession, build_id: str, *paths: str) -> dict[str, str]:
    rows = await db.scalars(
        select(BuildFile).where(BuildFile.build_id == build_id, BuildFile.path.in_(paths))
    )
    return {f.path: f.content for f in rows}


def _stamp_of(agent_yaml: str | None) -> str | None:
    try:
        stamp = (yaml.safe_load(agent_yaml or "") or {}).get("template")
    except (yaml.YAMLError, AttributeError):
        return None
    return stamp if isinstance(stamp, str) and "@" in stamp else None


async def build_summary(db: AsyncSession, project_id: str) -> dict[str, Any] | None:
    """`summary` of the latest build, plus the template version the CURRENT build (the live
    version, which a revert may have moved off the latest) was built on and the latest one
    (None for a build with no stored package)."""
    latest = await latest_build(db, project_id)
    out = summary(latest)
    if out is None or latest is None:
        return out
    build = await current_build(db, project_id) or latest
    stamp = _stamp_of((await _stored_files(db, build.id, "agent.yaml")).get("agent.yaml"))
    out["templateVersion"] = out["latestTemplateVersion"] = None
    if stamp is not None:
        out["templateVersion"] = templates.stamp_version(stamp)
        try:
            out["latestTemplateVersion"] = templates.template_version(stamp.partition("@")[0])
        except OSError:
            pass
    return out


async def on_latest_template(db: AsyncSession, build: Build) -> bool:
    """Whether `build` was made on the latest version of its plan's template. False when its
    stamp or plan can't be read: re-rendering it could change its template."""
    stamp = _stamp_of((await _stored_files(db, build.id, "agent.yaml")).get("agent.yaml"))
    prd_data = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == build.project_id, PrdVersion.version == build.prd_version
        )
    )
    if stamp is None or not isinstance(prd_data, dict):
        return False
    name = never_employee(PrdView.model_validate(prd_data).template)
    try:
        return stamp == f"{name}@{templates.template_version(name)}"
    except OSError:
        return False


async def plan_template_rebuild(
    db: AsyncSession, project_id: str
) -> tuple[dict[str, str], str | None, int]:
    """The stored slots to re-render, the warning to show (or None) and the plan version to
    build from: all of the CURRENT build (a revert keeps its plan and slots). Raises
    `BuildConflict` when the agent has no stored package or is already on the latest
    template."""
    build = await current_build(db, project_id) or await latest_build(db, project_id)
    if build is None:
        raise BuildConflict(NOT_REBUILDABLE_MESSAGE)
    files = await _stored_files(db, build.id, "agent.yaml", *templates.SLOT_PATHS)
    slots = {p: files[p] for p in templates.SLOT_PATHS if p in files}
    stamp = _stamp_of(files.get("agent.yaml"))
    if stamp is None or len(slots) != len(templates.SLOT_PATHS):
        raise BuildConflict(NOT_REBUILDABLE_MESSAGE)
    prd_data = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == project_id, PrdVersion.version == build.prd_version
        )
    )
    if not isinstance(prd_data, dict):
        raise BuildConflict(NOT_REBUILDABLE_MESSAGE)
    name = never_employee(PrdView.model_validate(prd_data).template)
    latest = templates.template_version(name)
    if stamp == f"{name}@{latest}":
        raise BuildConflict(LATEST_TEMPLATE_MESSAGE)
    old = templates.stamp_version(stamp)
    major_changed = stamp.partition("@")[0] != name or _major(old) != _major(latest)
    return slots, MAJOR_BUMP_WARNING if major_changed else None, build.prd_version


async def latest_build(db: AsyncSession, project_id: str) -> Build | None:
    return await db.scalar(
        select(Build)
        .where(Build.project_id == project_id, Build.candidate.is_(False))
        .order_by(Build.created_at.desc(), Build.id.desc())
        .limit(1)
    )


async def start_build(
    app: FastAPI,
    db: AsyncSession,
    project: Project,
    prd_version: int,
    slots: dict[str, str] | None = None,
    actor: str = "owner",
    *,
    keep_status: bool = False,
    actor_user_id: str | None = None,
    spawn: bool = True,
    personal_token_id: str | None = None,
    actor_id: str | None = None,
    payer_id: str | None = None,
) -> Build:
    """Set the project `building`, add its Build row, commit, and start the build in the
    background. The caller holds the project row lock and has checked the state. With
    `slots`, the build re-renders them on the current template and makes no builder
    model call. `actor`: who started it ("collaborator" for one of the agent's
    collaborators), recorded on the version it makes; `actor_user_id`: that collaborator,
    whose build's spend counts toward the agent's helper allowance. With `keep_status` (a change to a
    built agent) the project keeps its status, so the live version stays usable while the
    change builds. With `spawn` False the caller runs the build itself: it must await
    `run_build` for the returned build at once (a team build does, member by member).
    `personal_token_id`: the personal token that started it (its model tokens carry it).
    `actor_id`: the co-editor or collaborator who started it (named on its Changes line).
    `payer_id`: the co-editor who started it: its model calls and test cases are spent on
    their own account and caps (None: the owner's)."""
    plan = await db.scalar(
        select(PrdVersion.data).where(
            PrdVersion.project_id == project.id, PrdVersion.version == prd_version
        )
    )
    never_employee((plan or {}).get("template", ""))  # an employee is activated, never built
    if build_running(project.id):
        raise BuildConflict(busy_message(project.id))
    _running.add(project.id)
    try:
        build = Build(
            project_id=project.id,
            owner_id=project.owner_id,
            prd_version=prd_version,
            stages=initial_stages(),
            cases=[],
            checks=[],
            payer_id=payer_id,  # what starts later from it (its rebuild check) is theirs too
        )
        db.add(build)
        if not keep_status:
            project.status = "building"
        await db.commit()  # the build's own sessions must see the rows
    except BaseException:
        _running.discard(project.id)
        raise
    if not spawn:
        return build
    args = (app, project.id, build.id) if slots is None else (app, project.id, build.id, slots)
    kw: dict[str, Any] = {"actor": actor, "actor_user_id": actor_user_id}
    if actor_id is not None:  # passed only when set
        kw["actor_id"] = actor_id
    if payer_id is not None:  # passed only when set
        kw["payer_id"] = payer_id
    if personal_token_id is not None:  # passed only when set
        kw["personal_token_id"] = personal_token_id
    # what the build starts after it (its Hidden and Core tests, the saved-test check) counts
    # on the token too
    task = asyncio.create_task(run_acting_for(personal_token_id, run_build(*args, **kw)))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return build


async def build_candidate(
    app: FastAPI, project_id: str, prd_version: int, slots: dict[str, str]
) -> Build:
    """Build `slots` (prompt.md as given) as a candidate and wait for it: checks and test
    cases run as for any build, but a candidate never becomes a version, the latest build or
    the live one, and never changes the project's status. Raises `BuildConflict` when a build
    of the project is running. Returns the finished build (`ready` or `build_failed`)."""
    if build_running(project_id):
        raise BuildConflict(busy_message(project_id))
    _running.add(project_id)
    _candidates.add(project_id)
    try:
        async with app.state.sessionmaker() as s:
            project = await s.get(Project, project_id)
            if project is None:
                raise BuildConflict(NOT_REBUILDABLE_MESSAGE)
            build = Build(
                project_id=project_id,
                owner_id=project.owner_id,
                prd_version=prd_version,
                candidate=True,
                stages=initial_stages(),
                cases=[],
                checks=[],
            )
            s.add(build)
            await s.commit()
            build_id = build.id
        await run_build(app, project_id, build_id, slots, candidate=True)
    finally:
        _running.discard(project_id)
        _candidates.discard(project_id)
    async with app.state.sessionmaker() as s:
        done = await s.get(Build, build_id)
        assert done is not None
        return done


async def stop_builds() -> None:
    """Cancel running builds and wait for them (app shutdown, tests). Each one records
    itself as interrupted."""
    tasks = list(_tasks)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def recover_interrupted(app: FastAPI) -> None:
    """On startup: builds and projects left `building` by a restart become `build_failed`,
    and `preview`, `judge` and `improver` tokens left live by it are revoked (they are always
    ephemeral: the case runner, the judge and the improver issue and revoke them).

    Assumes a single API process: `_running` only knows this process's builds, so with
    several workers one would fail (and revoke the preview tokens of) builds another is
    still running."""
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        builds = await s.scalars(select(Build).where(Build.status == "building"))
        for b in builds:
            if b.project_id in _running:
                continue
            b.status = "build_failed"
            b.error = INTERRUPTED_MESSAGE
            b.stages = _failed_stages(b.stages)
            b.finished_at = now
        projects = await s.scalars(select(Project).where(Project.status == "building"))
        for p in projects:
            if p.id not in _running:
                p.status = "build_failed"
        if not _running:  # no case run can hold a live preview token
            await s.execute(
                update(ModelToken)
                .where(
                    ModelToken.purpose.in_(("preview", "judge", "improver")),
                    ModelToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
        await s.commit()


def _failed_stages(stages: list[dict[str, str]]) -> list[dict[str, str]]:
    out = copy.deepcopy(stages)
    for s in out:
        if s["status"] == "in_progress":
            s["status"] = "failed"
            return out
    if any(s["status"] == "failed" for s in out):
        return out
    for s in out:  # nothing in progress or failed: fail the first unfinished stage
        if s["status"] == "waiting":
            s["status"] = "failed"
            break
    return out


@dataclass
class _State:
    build_id: str
    project_id: str
    owner_id: str
    prd: PrdView
    stages: list[dict[str, str]] = field(default_factory=initial_stages)
    cases: list[dict[str, Any]] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)  # failed package checks, plain sentences
    round: int = 0
    slots: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] | None = None
    reports: int = 0
    last_failure: str | None = None  # the message if the build ends on the last report
    documents: bool | None = None  # whether the agent has ready documents (checked once)
    learned_rules: str = ""  # the live version's learned rules, kept by a plan build
    skills: list[SkillDoc] = field(default_factory=list)  # the plan's pins, resolved once
    # The collaborator who started the build: its spend counts toward the helper allowance.
    actor_user_id: str | None = None
    # The personal token that started the build: its model tokens carry it.
    personal_token_id: str | None = None
    # The co-editor who started the build: its model tokens are theirs (None: the owner's).
    payer_id: str | None = None

    def set(self, index: int, status: str) -> None:
        self.stages = copy.deepcopy(self.stages)
        self.stages[index]["status"] = status


async def _save(app: FastAPI, state: _State) -> None:
    """Persist live progress in a short session of its own."""
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, state.build_id)
        if build is None:
            return
        build.stages = state.stages
        build.cases = state.cases
        build.checks = state.checks
        build.round = state.round
        await s.commit()


async def run_build(
    app: FastAPI,
    project_id: str,
    build_id: str,
    slots: dict[str, str] | None = None,
    candidate: bool = False,
    actor: str = "owner",
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
    actor_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """The background build. Never raises (except cancellation, after recording it). A
    candidate stores its files and outcome only: no version, no project status. `actor` is
    recorded on the version it makes; `payer_id` as for `start_build`."""
    state: _State | None = None
    status, error = "build_failed", ERROR_MESSAGE
    deadline: asyncio.Timeout | None = None
    try:
        state = await _load(app, project_id, build_id)
        state.actor_user_id = actor_user_id
        state.personal_token_id = personal_token_id
        state.payer_id = payer_id
        async with asyncio.timeout(build_timeout(state.prd.template)) as deadline:
            if slots is None:
                await _generate(app, state)
            else:
                await _rebuild(app, state, slots)
        status, error = "ready", None
    except _Stop as stop:
        error = str(stop)
    except (CapReached, SearchUnavailable) as exc:  # not the agent's fault: no fix round
        error = str(exc)
    except TimeoutError:
        if deadline is not None and deadline.expired():
            error = TIMEOUT_MESSAGE
        else:  # some other timeout inside the build, not its deadline
            log.exception("build %s failed for project %s", build_id, project_id)
    except asyncio.CancelledError:
        try:  # a second cancel can interrupt the wait, never the lock release
            await asyncio.shield(
                _finish(
                    app,
                    project_id,
                    build_id,
                    state,
                    "build_failed",
                    INTERRUPTED_MESSAGE,
                    candidate=candidate,
                    actor=actor,
                    actor_id=actor_id,
                    payer_id=payer_id,
                )
            )
        finally:
            _running.discard(project_id)
        raise
    except Exception:
        log.exception("build %s failed for project %s", build_id, project_id)
    if payer_id is not None:  # the co-editor's own limit: no amount for either to read
        error = for_coeditor(error)
    try:
        await _finish(
            app,
            project_id,
            build_id,
            state,
            status,
            error,
            slots is not None,
            candidate=candidate,
            actor=actor,
            actor_id=actor_id,
            payer_id=payer_id,
        )
    finally:
        _running.discard(project_id)


async def _load(app: FastAPI, project_id: str, build_id: str) -> _State:
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, build_id)
        project = await s.get(Project, project_id)
        if build is None or project is None:
            raise _Stop(ERROR_MESSAGE)
        version = await s.scalar(
            select(PrdVersion).where(
                PrdVersion.project_id == project_id, PrdVersion.version == build.prd_version
            )
        )
        if version is None:
            raise _Stop(ERROR_MESSAGE)
        live = await current_build(s, project_id)
        rules = ""
        if live is not None:
            prompt = (await _stored_files(s, live.id, "prompt.md")).get("prompt.md", "")
            rules = split_rules(prompt)[1]
        return _State(
            build_id=build_id,
            project_id=project_id,
            owner_id=project.owner_id,
            prd=PrdView.model_validate(version.data),
            stages=copy.deepcopy(build.stages) or initial_stages(),
            learned_rules=rules,
        )


REBUILT_REASON = "The agent was rebuilt."


async def _finish(
    app: FastAPI,
    project_id: str,
    build_id: str,
    state: _State | None,
    status: str,
    error: str | None,
    template_rebuild: bool = False,
    candidate: bool = False,
    actor: str = "owner",
    actor_id: str | None = None,
    payer_id: str | None = None,
) -> None:
    """Record the outcome on the build and the project. Never raises. A ready build becomes
    the agent's next version in the same transaction, then any improvement proposal made on
    the old version closes; a candidate records its own outcome only. A new plan version
    starts writing the agent's Hidden and Core tests when it has none, and is checked against
    the saved tests (a warning) when it replaces a built version. `payer_id`: the co-editor
    whose build it is; that check and test writing are on their account too."""
    new_version = plan_version = False
    owner_id = ""
    checked: int | None = None  # the new version's number, when its check is pending
    try:
        async with app.state.sessionmaker() as s:
            build = await s.get(Build, build_id)
            if build is not None:
                stages = state.stages if state else build.stages
                if status == "ready":
                    stages = [{**st, "status": "completed"} for st in stages]
                else:
                    stages = _failed_stages(stages)
                build.stages = stages
                if state is not None:
                    build.cases = state.cases
                    build.checks = state.checks
                    build.round = state.round
                build.status = status
                build.error = error
                build.finished_at = datetime.now(UTC)
                if state is not None and state.files:
                    await s.execute(delete(BuildFile).where(BuildFile.build_id == build_id))
                    stored = dict(state.files)
                    if status == "ready" and templates.uses_knowledge(state.prd.tools):
                        # The download's own Dockerfile, pyproject.toml and README, as this
                        # build's template and prices render them: a later template change
                        # must not alter what an earlier build downloads.
                        variants = templates.standalone_files(
                            state.prd,
                            state.files,
                            build_id=build_id,
                            catalog=app.state.catalog,
                            skills=state.skills,
                        )
                        for p in templates.STANDALONE_PATHS:
                            if p in variants:
                                stored[f"{STANDALONE_PREFIX}{p}"] = variants[p]
                    s.add_all(
                        BuildFile(build_id=build_id, path=p, content=c)
                        for p, c in sorted(stored.items())
                    )
                    await s.flush()
                if status == "ready" and not candidate:
                    kind = "template" if template_rebuild else "plan"
                    summary = None
                    prompt = (state.files or {}).get("prompt.md", "") if state else ""
                    if kind == "plan" and split_rules(prompt)[1]:
                        summary = plan_summary(build.prd_version, rules_kept=True)
                    base = await current_version(s, project_id) if kind == "plan" else None
                    version = await add_version(
                        s, build, kind, app.state.settings, summary, actor=actor, actor_id=actor_id
                    )
                    if base is not None and await _checkable(s, project_id, base):
                        from zerolag.versions import rebuild_check  # it runs the agent

                        await rebuild_check.mark_pending(s, version, base.number)
                        checked = version.number
                    new_version = True
                    plan_version, owner_id = kind == "plan", build.owner_id
            project = await s.get(Project, project_id)
            if not candidate and project is not None:
                if project.status == "building":
                    project.status = status
                elif status == "ready" and project.status == "build_failed":
                    project.status = "ready"  # a change built on a failed agent made it usable
            await s.commit()
    except Exception:
        log.exception("could not record the outcome of build %s", build_id)
        return
    if new_version:
        await close_proposals(app, project_id)
    if checked is not None and app.state.settings.rebuild_check_on_build:
        # one task: the agent's tests are written first (when due), then the check runs; both
        # need the agent's one run slot, so they never race for it
        _start_check(
            app, project_id, owner_id, checked, pools_first=plan_version, payer_id=payer_id
        )
    elif plan_version:
        _after_plan_version(app, project_id, owner_id, payer_id)


def _payer_kw(payer_id: str | None) -> dict[str, str]:
    """`payer_id` as a keyword only when set (a co-editor's work; the owner's passes none)."""
    return {} if payer_id is None else {"payer_id": payer_id}


def _start_check(
    app: FastAPI,
    project_id: str,
    owner_id: str,
    number: int,
    *,
    pools_first: bool,
    payer_id: str | None = None,
) -> None:
    """Check the rebuild against the saved tests in the background, after writing the agent's
    Hidden and Core tests when that is due. Never raises."""
    from zerolag.versions import rebuild_check  # it runs the agent, which imports the build

    try:
        rebuild_check.start(
            app,
            project_id,
            number,
            owner_id=owner_id if pools_first else None,
            **_payer_kw(payer_id),
        )
    except Exception:
        log.exception("could not start the rebuild check of project %s", project_id)


async def _checkable(s: Any, project_id: str, base: AgentVersion) -> bool:
    """A rebuild is checked when the version it replaces was built, the agent is a chat or io
    agent, and it has at least one saved test."""
    from zerolag.versions import cases as saved_cases

    if base.build_id is None:
        return False
    plan = await saved_cases.plan_data(s, project_id)
    if plan.get("template") not in saved_cases.AGENT_TEMPLATES:
        return False
    return bool(await saved_cases.list_rows(s, project_id))


def _after_plan_version(
    app: FastAPI, project_id: str, owner_id: str, payer_id: str | None = None
) -> None:
    """A new plan version: write the agent's Hidden and Core tests in the background (Level 8)
    when it has none. Never raises."""
    from zerolag.autonomy import pools  # pools run the agent, which imports the build

    try:
        pools.after_plan_version(app, project_id, owner_id, **_payer_kw(payer_id))
    except Exception:
        log.exception("could not start writing tests for project %s", project_id)


async def close_proposals(app: FastAPI, project_id: str) -> None:
    """The agent was rebuilt (or an AI employee got a new plan version): improvement proposals
    made on the old version close. Its own
    transaction, after the version's: a failure here never loses the build (and an approval
    still refuses a stale proposal). Never raises."""
    from zerolag.improve import store as improve_store  # the improver imports the build

    try:
        async with app.state.sessionmaker() as s:
            await improve_store.close_stale(s, project_id, REBUILT_REASON)
            await s.commit()
    except Exception:
        log.exception("could not close the improvement proposals of project %s", project_id)


async def _rebuild(app: FastAPI, state: _State, slots: dict[str, str]) -> None:
    """Re-render the stored slots and run the checks and test cases once: no model."""
    state.slots = dict(slots)
    passed, _ = await _report_done(app, state)
    if not passed:
        raise _Stop(state.last_failure or CASES_FAIL_MESSAGE)


async def _generate(app: FastAPI, state: _State) -> None:
    """The generation turn and its fix rounds. Returns when every check passes; raises
    `_Stop` with the plain reason otherwise."""
    prd_data = state.prd.model_dump(by_alias=True, mode="json", exclude={"changed"})
    fits = templates.manifest(never_employee(state.prd.template))["fits"]
    system = generation_prompt(prd_data, fits)
    model = app.state.settings.builder_model
    extras = _request_extras(app, model)
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": [{"type": "text", "text": START_TEXT}]}
    ]
    await _save(app, state)
    try:
        async with (
            app.state.sessionmaker() as db,
            builder_client(
                app,
                db,
                state.payer_id or state.owner_id,
                long_running=state.prd.template == "task",
                agent_id=state.project_id if state.actor_user_id is not None else None,
                actor_user_id=state.actor_user_id,
                personal_token_id=state.personal_token_id,
            ) as client,
        ):
            for _ in range(MAX_CALLS):
                response = await client.messages.create(
                    model=model,
                    max_tokens=MAX_TOKENS,
                    system=system,
                    tools=GENERATION_TOOLS,
                    messages=messages,
                    **extras,
                )
                blocks: list[dict[str, Any]] = []
                results: list[dict[str, Any]] = []
                reported = False
                for b in response.content:
                    if b.type == "text":
                        if b.text.strip():
                            blocks.append({"type": "text", "text": b.text})
                    elif b.type == "tool_use":
                        blocks.append(
                            {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
                        )
                        if reported:
                            results.append(_tool_result(b.id, _SKIPPED, is_error=True))
                            continue
                        if b.name == "report_done":
                            reported = True
                            passed, text = await _report_done(app, state)
                            if passed:
                                return
                            if state.reports > MAX_FIX_ROUNDS:
                                raise _Stop(state.last_failure or CASES_FAIL_MESSAGE)
                            results.append(_tool_result(b.id, text, is_error=True))
                        else:
                            text, is_error = await _dispatch(app, state, b.name, b.input)
                            results.append(_tool_result(b.id, text, is_error))
                if blocks:
                    messages.append({"role": "assistant", "content": blocks})
                if results:
                    messages.append({"role": "user", "content": results})
                elif blocks:
                    messages.append(
                        {"role": "user", "content": [{"type": "text", "text": NUDGE_TEXT}]}
                    )
                else:  # an empty reply: ask again without an empty assistant turn
                    messages[-1] = _with_nudge(messages[-1])
    except anthropic.RateLimitError as exc:
        raise _Stop(
            helper_refusal(exc) or await _cap_or_error(app, state.payer_id or state.owner_id)
        ) from None
    except anthropic.APIError:
        log.warning("build model call failed for build %s", state.build_id, exc_info=True)
        raise _Stop(ERROR_MESSAGE) from None
    raise _Stop(state.last_failure or GAVE_UP_MESSAGE)


def _with_nudge(message: dict[str, Any]) -> dict[str, Any]:
    content = list(message["content"])
    if not any(b.get("type") == "text" and b.get("text") == NUDGE_TEXT for b in content):
        content.append({"type": "text", "text": NUDGE_TEXT})
    return {"role": message["role"], "content": content}


class _WriteSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    content: str


async def _dispatch(app: FastAPI, state: _State, name: str, data: Any) -> tuple[str, bool]:
    if name != "write_slot":
        return f"There is no tool named '{name}'.", True
    try:
        slot = _WriteSlot.model_validate(data)
    except ValidationError:
        return "write_slot needs a 'path' and a 'content' string.", True
    if slot.path not in templates.SLOT_PATHS:
        return SLOT_PATH_MESSAGE, True
    if slot.path == "prompt.md":
        if not slot.content.strip():
            return "prompt.md can't be empty.", True
        # A rules section the model wrote is dropped; the live version's rules are kept.
        base = join_rules(slot.content, "")
        if not base.strip():
            return "prompt.md can't be empty.", True
        limit = checks.PROMPT_MAX - len(rules_block(state.learned_rules))
        if len(base) > limit:
            return (
                f"prompt.md is {len(base)} characters; the limit is "
                f"{limit}. Shorten it and write it again."
            ), True
        state.slots["prompt.md"] = join_rules(base, state.learned_rules)
        state.set(WRITE_PROMPT, "completed")
        if state.stages[WRITE_CASES]["status"] != "completed":
            state.set(WRITE_CASES, "in_progress")
        await _save(app, state)
        return "Saved prompt.md.", False
    try:
        # CPU-bound: off the event loop. The plan's tools decide which tool checks are allowed.
        await asyncio.to_thread(
            parse_cases,
            slot.content,
            tools=state.prd.tools,
            template=never_employee(state.prd.template),
            task=state.prd.task,
        )
    except ValueError as e:
        return f"{e}. Fix it and write tests/cases.yaml again.", True
    state.slots["tests/cases.yaml"] = slot.content
    state.set(WRITE_CASES, "completed")
    await _save(app, state)
    return "Saved tests/cases.yaml.", False


def _shown(value: Any) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = " / ".join(f"{m['role']}: {m['content']}" for m in value)
    return text if len(text) <= 120 else text[:117] + "..."


async def _pinned_skills(app: FastAPI, state: _State) -> list[SkillDoc]:
    """The skills the plan pins, at their pinned versions, as the package carries them (the
    agent can't read Zerolag's library at run time). A pin that can't be read now (deleted
    skill, no such version, a colleague's skill no longer shared with the owner) is left
    out: the agent then has one skill fewer. A package keeps the text it was built with."""
    docs: list[SkillDoc] = []
    async with app.state.sessionmaker() as s:
        for ref in state.prd.skills:
            doc = await skills_library.resolve(
                s, state.owner_id, ref.name, ref.version, ref.owner_id
            )
            if doc is not None:
                docs.append(doc)
    return docs


async def _report_done(app: FastAPI, state: _State) -> tuple[bool, str]:
    """Checks 1-6. Returns (passed, the failures as the model's tool_result)."""
    state.reports += 1
    state.cases = []
    state.checks = []
    for i in (WRITE_PROMPT, WRITE_CASES):
        if state.stages[i]["status"] != "completed":
            path = templates.SLOT_PATHS[i]
            state.set(i, "completed" if path in state.slots else "failed")
    for i in (CHECK, START, RUN, READY):
        state.set(i, "waiting")
    state.set(CHECK, "in_progress")
    await _save(app, state)

    if state.prd.skills and not state.skills:
        state.skills = await _pinned_skills(app, state)
    # Rendering, the static checks and parsing are CPU-bound: run them off the event loop.
    files = await asyncio.to_thread(
        partial(
            templates.render,
            state.prd,
            state.slots,
            build_id=state.build_id,
            catalog=app.state.catalog,
            skills=state.skills,
        )
    )
    state.files = files
    static = await asyncio.to_thread(checks.static, state.prd, files, state.skills)
    failed = [c for c in static if not c.passed]
    if failed:
        state.set(CHECK, "failed")
        state.checks = [f"{c.name}: {c.detail}" for c in failed]
        lines = [f"- {c.name}: {c.detail}" for c in failed]
        return await _failed(app, state, CHECKS_FAIL_MESSAGE, "Some checks failed:", lines)

    state.set(CHECK, "completed")
    state.set(START, "in_progress")
    await _save(app, state)
    cases = await asyncio.to_thread(
        parse_cases,
        state.slots["tests/cases.yaml"],
        list(state.prd.tools),
        never_employee(state.prd.template),
        state.prd.task,
    )

    _cite_pages(state.prd, cases)
    knowledge_cases = [i for i, c in enumerate(cases) if is_knowledge_case(c)]
    documents = await _prepare_knowledge(app, state)
    waiting = [] if documents else knowledge_cases
    positions = [i for i in range(len(cases)) if i not in waiting]
    # Not run: neither passed nor failed (`needs_documents`; never counted either way).
    skipped = [
        CaseResult(i, _case_shown(cases[i]), passed=False, needs_documents=True) for i in waiting
    ]
    state.cases = [r.to_dict() for r in skipped]
    if not positions:  # every case waits for documents: nothing to start the agent for
        state.set(START, "completed")
        state.set(RUN, "completed")
        state.set(READY, "completed")
        await _save(app, state)
        return True, (
            "All checks passed. The agent is ready. "
            f"{len(skipped)} document check(s) wait until the agent has documents."
        )

    async def on_started() -> None:  # /health answered
        state.set(START, "completed")
        state.set(RUN, "in_progress")
        await _save(app, state)

    def shown(result: CaseResult) -> CaseResult:
        """A co-editor's run: a spending refusal in a case reads only the plain co-editor
        sentence, for them and for the owner (and the builder)."""
        if state.payer_id is None:
            return result
        failures = [for_coeditor(f) or "" for f in result.failures]
        return dataclasses.replace(result, failures=failures)

    async def on_case(result: CaseResult) -> None:
        result = dataclasses.replace(shown(result), index=positions[result.index])
        state.cases = sorted([*state.cases, result.to_dict()], key=lambda c: c["index"])
        await _save(app, state)

    run = run_task_cases if never_employee(state.prd.template) == "task" else run_cases
    token_kw: dict[str, Any] = {}
    if state.personal_token_id is not None:  # passed only when set
        token_kw["personal_token_id"] = state.personal_token_id
    try:
        results = await run(
            app,
            state.payer_id or state.owner_id,
            files,
            [cases[i] for i in positions],
            on_case,
            on_started,
            project_id=state.project_id,
            tools=list(state.prd.tools),
            actor_user_id=state.actor_user_id,
            **token_kw,
        )
    except StartFailed as e:
        state.set(START, "failed")
        state.checks = [str(e)]  # already a plain sentence
        return await _failed(app, state, CHECKS_FAIL_MESSAGE, "The agent didn't start:", [f"- {e}"])
    state.set(START, "completed")
    failing = [shown(r) for r in results if not r.passed]
    if failing:
        state.set(RUN, "failed")
        lines = [
            f'- Test case {positions[r.index] + 1} (input: "{_shown(r.input)}"): '
            + "; ".join(r.failures)
            for r in failing
        ]
        return await _failed(app, state, CASES_FAIL_MESSAGE, "Some test cases failed:", lines)
    state.set(RUN, "completed")
    state.set(READY, "completed")
    await _save(app, state)
    if skipped:
        return True, (
            "All checks passed. The agent is ready. "
            f"{len(skipped)} document check(s) wait until the agent has documents."
        )
    return True, "All checks passed. The agent is ready."


def _case_shown(case: Case | TaskCase) -> Any:
    if isinstance(case, TaskCase):
        return _task_shown(case)
    return case.input if isinstance(case.input, str) else [m.model_dump() for m in case.input]


def _cite_pages(prd: PrdView, cases: list[Any]) -> None:
    """A citation check asks for the page or unit only when the plan's knowledge must cite."""
    if prd.knowledge is None:
        return
    for case in cases:
        for check in case.checks:
            if isinstance(check, CitesDocument):
                check.page = prd.knowledge.must_cite


async def _prepare_knowledge(app: FastAPI, state: _State) -> bool:
    """Connect what the plan's knowledge section names (missing company bases are left out:
    the plan view shows them) and say whether the agent has any ready document. True for an
    agent that doesn't use knowledge. Runs once per build: fix rounds reuse the answer."""
    if state.documents is None:
        state.documents = await _knowledge_ready(app, state)
    return state.documents


async def _knowledge_ready(app: FastAPI, state: _State) -> bool:
    knowledge = state.prd.knowledge
    if knowledge is None and "knowledge_search" not in state.prd.tools:
        return True
    async with app.state.sessionmaker() as s:
        if knowledge is not None:
            await connect_plan(
                s,
                state.owner_id,
                state.project_id,
                knowledge.own_documents,
                knowledge.company_knowledge,
            )
        ready = await has_ready_documents(s, state.project_id)
        await s.commit()
    return ready


async def _failed(
    app: FastAPI, state: _State, message: str, heading: str, lines: list[str]
) -> tuple[bool, str]:
    state.last_failure = message
    if state.reports <= MAX_FIX_ROUNDS:  # a fix round follows: the model rewrites first
        state.round = state.reports
        state.set(WRITE_PROMPT, "in_progress")
        for i in (CHECK, START, RUN, READY):
            state.set(i, "waiting")
    await _save(app, state)
    left = MAX_FIX_ROUNDS - state.round + 1
    text = "\n".join(
        [
            heading,
            *lines,
            "",
            (
                "Fix these with write_slot, then call report_done again "
                f"(fix round {state.round} of {MAX_FIX_ROUNDS}; {left} left including this one)."
            ),
        ]
    )
    return False, text


async def _cap_or_error(app: FastAPI, owner_id: str) -> str:
    """The spending refusal (with the admin contact) when a limit refused the call;
    otherwise (a provider rate limit passed through) the generic error. Never raises."""
    try:
        async with app.state.sessionmaker() as s:
            user = await s.get(User, owner_id)
            if message := await limit_message(s, user, app.state.settings, datetime.now(UTC)):
                return message
    except Exception:
        log.exception("could not check the daily cap for %s", owner_id)
    return ERROR_MESSAGE
