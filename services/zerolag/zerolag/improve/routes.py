"""/api/projects/{id}/improvements: start an improvement, follow it, and approve, retry or
discard its proposal.

Owner-scoped through `OwnerScope`: another person's project or improvement is a 404. Every
write is committed before the response is sent.
"""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from zerolag.accounts.models import User
from zerolag.autonomy import history, shadow
from zerolag.builder.loop import CAP_MESSAGE
from zerolag.builder.models import PrdVersion, Project
from zerolag.builder.routes import Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.identity import load_plan
from zerolag.employees.plan import EMPLOYEE
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate import rules
from zerolag.generate.build import (
    TEMPLATE_FIRST_MESSAGE,
    build_running,
    busy_message,
    on_latest_template,
)
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import split_rules
from zerolag.improve import gate, improver, screen, store
from zerolag.improve import run as improve_run
from zerolag.improve.models import Improvement
from zerolag.proxy.limits import effective_cap, spent_today
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.scoped import OwnerScope, owner_scope
from zerolag.versions import cases as saved
from zerolag.versions import runs
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion
from zerolag.versions.routes import _changes

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects", tags=["improve"])

Scope = Annotated[OwnerScope, Depends(owner_scope)]

MAX_ATTEMPTS = 3
SUGGEST_AT = 3  # waiting fixes before Studio suggests an improvement
IMPROVE_TEMPLATES = ("chat", "io", "employee")

WRONG_TEMPLATE = "Only chat and io agents and AI employees can learn from feedback for now."
NO_VERSION = "Build the agent before improving it."
REVIEW_WAITING = "Approve or discard the proposal that's waiting first."
NO_CASES = "Add saved test cases first: Improve needs them to measure the change."
NOT_IN_REVIEW = "Only a proposal waiting for review can be approved."
# A Level 7 proposal (made before the release gate) is held to these two; a Level 8 one to the
# gate (`improve.gate`): its blocking rules refuse, its other failed rules need accepting.
HAS_REGRESSIONS = "This proposal breaks saved tests that passed before, so it can't be approved."
NO_GAIN = "This proposal doesn't pass more saved tests than the live version."
STALE = "The agent changed since this proposal was made. Start a new one."
STALE_REASON = "The agent changed since this proposal was made."
NO_CANDIDATE = "This proposal's candidate is gone. Start a new one."
SCORECARD_UNREADABLE = "This proposal's scorecard can't be read. Discard it and improve again."
NOT_RETRYABLE = "This proposal can't be tried again."
OUT_OF_TRIES = "This proposal has had its 3 tries. Discard it and start again."
NOT_DISCARDABLE = "Only a proposal waiting for review or one that failed can be discarded."

# The improver's own failures (step 3): a retry may do better. A failure before it (the live
# run, nothing to improve) is not retried: the owner starts a new improvement.
_IMPROVER_FAILURES = (
    improver.UNREAD,
    improver.TOO_LONG,
    improver.NOTHING,
    improver.UNREACHED,
    rules.TOO_MANY_OPS,
    rules.BAD_OPS,
    screen.DROPPED,
)


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sentence: str | None = Field(default=None, min_length=1, max_length=improver.MAX_SENTENCE)
    # The owner accepts the gate's warnings (failed rules they may waive).
    accept_warnings: bool = Field(default=False, alias="acceptWarnings")


class DiscardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=improver.MAX_REASON)


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _now() -> datetime:
    return datetime.now(UTC)


# --- reading ------------------------------------------------------------------------------------


def _retryable(row: Improvement, card: dict[str, Any] | None = None) -> bool:
    """From review with regressions or a core case the candidate broke (one the live version
    passes), or failed at or after the improver step. A core case failing on the live version
    too can't be fixed by a retry: the improver never sees core cases."""
    if row.status == "review":
        return row.regressions > 0 or (row.gate_rule == "core" and _core_broken(card))
    if row.status == "failed":
        return row.new_rules is not None or row.error in _IMPROVER_FAILURES
    return False


def _core_broken(card: dict[str, Any] | None) -> bool:
    """Whether the scorecard shows a core case the candidate broke; True when it can't be read
    (the gate's `core` rule then stands for it)."""
    if card is None:
        return True
    core = (card.get("pools") or {}).get("core") or {}
    broken = core.get("broken")
    return not isinstance(broken, int) or broken > 0


def _scorecard(settings: Any, row: Improvement) -> dict[str, Any] | None:
    """The gate's scorecard; None before the gate ran (a Level 7 proposal) or when it can't be
    opened."""
    if row.scorecard_ciphertext is None:
        return None
    try:
        card = feedback_store.open_sealed(row.scorecard_ciphertext, settings)
    except ConnectionsError:
        return None
    return card if isinstance(card, dict) else None


def _gate_failed(row: Improvement, card: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """(blocking, warnings) from the gate's failed rules; a scorecard that can't be read falls
    back to the first failed rule and the regression count."""
    failed = card.get("failed") if card is not None else None
    if not isinstance(failed, list):
        failed = [row.gate_rule] if row.gate_rule else []
        if row.regressions > 0:
            failed.append("regression")
    return gate.split_failed([str(r) for r in failed])


def _blocked_sentence(row: Improvement, card: dict[str, Any] | None) -> str | None:
    """The sentence refusing an approval the gate (or, before it, Level 7) can't allow. A
    scorecard that was sealed but can't be opened refuses plainly: its warnings can't be
    shown, so they can't be accepted."""
    if row.scorecard_ciphertext is not None and card is None:
        return SCORECARD_UNREADABLE
    if row.gate_passed is None:
        if row.regressions > 0:
            return HAS_REGRESSIONS
        if row.candidate_passed <= row.live_passed:
            return NO_GAIN
        return None
    blocking, _warnings = _gate_failed(row, card)
    if blocking:
        return gate.GATE_BLOCKED.format(rule=gate.RULE_TEXT[blocking[0]])
    return None


async def _approve_blocked(db: Any, settings: Any, row: Improvement) -> str | None:
    """Why a proposal in review can't be approved, as the sentence an approval would answer;
    None when it can (or when it isn't in review). Warnings the owner may accept don't block."""
    if row.status != "review":
        return None
    if (blocked := _blocked_sentence(row, _scorecard(settings, row))) is not None:
        return blocked
    if await _employee_base(db, row) is not None:  # no candidate build: its rules are the change
        return None if row.new_rules is not None else NO_CANDIDATE
    build = await db.get(Build, row.candidate_build_id) if row.candidate_build_id else None
    if build is None or build.status != "ready":
        return NO_CANDIDATE
    return None


async def _employee_base(db: Any, row: Improvement) -> AgentVersion | None:
    """The proposal's base version when it is an AI employee's (no build); else None."""
    base = await db.get(AgentVersion, row.base_version_id)
    return base if base is not None and base.build_id is None else None


async def _json(request: Request, scope: OwnerScope, row: Improvement) -> dict[str, Any]:
    db, settings = scope.db, request.app.state.settings
    error = row.error
    results: list[Any] = []
    if row.results_ciphertext is not None:
        try:
            opened = feedback_store.open_sealed(row.results_ciphertext, settings)
            results = opened if isinstance(opened, list) else []
        except ConnectionsError as e:
            error = str(e)
    ids = [str(i) for i in row.feedback_ids or []]
    items = (
        list(
            await db.scalars(
                select(FeedbackItem)
                .where(FeedbackItem.id.in_(ids))
                .order_by(FeedbackItem.created_at, FeedbackItem.id)
            )
        )
        if ids
        else []
    )
    feedback: list[dict[str, Any]] = []
    try:
        feedback = [feedback_store.item_json(item, settings) for item in items]
    except ConnectionsError as e:
        error = error or str(e)
    base = await db.get(AgentVersion, row.base_version_id)
    if row.status == "approved":
        proposed = row.version_number
    else:
        proposed = next(
            (i.version_number for i in items if i.status == "proposed" and i.version_number),
            None,
        )
        if proposed is None and row.status == "review":  # a proposal with no linked feedback
            proposed = await store.next_version_number(db, row.project_id)
    blocked = await _approve_blocked(db, settings, row)
    card = _scorecard(settings, row)
    return {
        "id": row.id,
        "status": row.status,
        "stage": row.stage,
        "attempt": row.attempt,
        "maxAttempts": MAX_ATTEMPTS,
        "baseVersion": base.number if base is not None else None,
        "proposedVersion": proposed,
        "sentence": row.sentence,
        "oldRules": row.old_rules,
        "newRules": row.new_rules,
        "diff": store.diff(row.old_rules or "", row.new_rules),
        "livePassed": row.live_passed,
        "liveTotal": row.live_total,
        "candidatePassed": row.candidate_passed,
        "candidateTotal": row.candidate_total,
        "regressions": row.regressions,
        "results": results,
        "feedback": feedback,
        "error": error,
        "canApprove": row.status == "review" and blocked is None,
        "approveBlocked": blocked,
        "canRetry": _retryable(row, card) and row.attempt < MAX_ATTEMPTS,
        "trigger": row.trigger,
        "gatePassed": row.gate_passed,
        "gateRule": row.gate_rule,
        "scorecard": card,
        "createdAt": _iso(row.created_at),
        "finishedAt": _iso(row.finished_at),
    }


async def _improvement(scope: OwnerScope, project: Project, iid: str) -> Improvement:
    row = await scope.get(Improvement, iid)
    if row.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    return row


async def _locked(scope: OwnerScope, project_id: str, iid: str) -> tuple[Project, Improvement]:
    """The project, locked (a build or another approval starting now waits), and the
    improvement as it now is."""
    db = scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)
    row = await _improvement(scope, project, iid)
    await db.refresh(row)
    return project, row


async def _write_back(request: Request, item_ids: list[str]) -> None:
    """Tell a caller's agent the new statuses now (the sync does it otherwise)."""
    for item_id in item_ids:
        try:
            await feedback_store.write_back(request.app, item_id)
        except Exception:
            log.warning("couldn't write a feedback status back to an agent", exc_info=True)


async def _refuse_closed(
    request: Request, scope: OwnerScope, row: Improvement, reason: str, detail: str
) -> NoReturn:
    """Close this proposal (and any other open one) with `reason`, commit, and refuse."""
    moved = await store.close_stale(scope.db, row.project_id, reason)
    if row.status != "discarded":  # a failed proposal being retried
        moved += await store.close(scope.db, row, reason)
    await scope.db.commit()
    await _write_back(request, moved)
    raise HTTPException(status_code=409, detail=detail)


async def _refuse_stale(
    request: Request, scope: OwnerScope, project: Project, row: Improvement
) -> None:
    """Close a proposal whose base version is no longer the current one, commit, and refuse."""
    current = await versions_store.current_version(scope.db, project.id)
    if current is not None and current.id == row.base_version_id:
        return
    await _refuse_closed(request, scope, row, STALE_REASON, STALE)


async def _cap_reached(scope: OwnerScope, request: Request, owner_id: str) -> str | None:
    user = await scope.db.get(User, owner_id)
    if user is None:
        return None
    cap = effective_cap(user, request.app.state.settings)
    if await spent_today(scope.db, owner_id, _now()) >= cap:
        return CAP_MESSAGE.format(cap=f"{cap:.2f}")
    return None


async def _template(scope: OwnerScope, project_id: str, build: Build | None) -> str:
    """The template of the current build's plan (else the latest plan)."""
    if build is not None:
        data = await scope.db.scalar(
            select(PrdVersion.data).where(
                PrdVersion.project_id == project_id, PrdVersion.version == build.prd_version
            )
        )
        plan = data if isinstance(data, dict) else {}
    else:
        plan = await saved.plan_data(scope.db, project_id)
    return str(plan.get("template") or "")


# --- routes -------------------------------------------------------------------------------------


@router.post("/{project_id}/improvements", status_code=202)
async def start_improvement(
    project_id: str, request: Request, scope: Scope, _json_body: Json
) -> dict[str, Any]:
    """Start an improvement in the background; poll it for its progress and proposal."""
    app, db = request.app, scope.db
    project = await scope.get(Project, project_id)
    await db.refresh(project, with_for_update=True)
    version = await versions_store.current_version(db, project.id)
    build = (
        await db.get(Build, version.build_id)
        if version is not None and version.build_id is not None
        else None
    )
    template = await _template(scope, project.id, build)
    if template not in IMPROVE_TEMPLATES:
        raise HTTPException(status_code=409, detail=WRONG_TEMPLATE)
    # An AI employee's version is its plan and learned rules: no build, no template to be on.
    employee = template == EMPLOYEE
    if employee and (version is None or version.build_id is not None):
        raise HTTPException(status_code=409, detail=runs.NO_VERSION)
    if not employee and (version is None or build is None):
        raise HTTPException(status_code=409, detail=NO_VERSION)
    if build is not None and not await on_latest_template(db, build):
        raise HTTPException(status_code=409, detail=TEMPLATE_FIRST_MESSAGE)
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    if runs.busy(project.id):
        raise HTTPException(status_code=409, detail=await runs.busy_detail(db, project.id))
    rows = list(
        await db.scalars(
            select(Improvement).where(
                Improvement.project_id == project.id,
                Improvement.status.in_(("running", "review")),
            )
        )
    )
    for row in rows:
        improve_run.end_if_interrupted(row)  # cut off by a restart: no run here owns it
    if any(r.status == "review" for r in rows):
        raise HTTPException(status_code=409, detail=REVIEW_WAITING)
    if await saved.count(db, project.id) == 0:
        raise HTTPException(status_code=409, detail=NO_CASES)
    capped = await _cap_reached(scope, request, project.owner_id)
    if capped:
        raise HTTPException(status_code=429, detail=capped)
    if build is None:
        old_rules = version.rules or ""
    else:
        prompt = await db.scalar(
            select(BuildFile.content).where(
                BuildFile.build_id == build.id, BuildFile.path == "prompt.md"
            )
        )
        old_rules = split_rules(prompt or "")[1]
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=await runs.busy_detail(db, project.id))
    try:
        row = Improvement(
            project_id=project.id,
            owner_id=project.owner_id,
            status="running",
            attempt=1,
            base_version_id=version.id,
            old_rules=old_rules,
        )
        db.add(row)
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    improve_run.start(app, row.id, project.id)
    out = await _json(request, scope, row)
    await db.commit()
    return out


@router.get("/{project_id}/improvements/latest")
async def latest_improvement(project_id: str, request: Request, scope: Scope) -> dict[str, Any]:
    db = scope.db
    project = await scope.get(Project, project_id)
    rows = list(
        await db.scalars(
            select(Improvement).where(
                Improvement.project_id == project.id,
                Improvement.status.in_(("running", "review")),
            )
        )
    )
    ended = [improve_run.end_if_interrupted(r) for r in rows]
    if any(ended):
        await db.commit()
    latest = await db.scalar(
        select(Improvement)
        .where(Improvement.project_id == project.id)
        .order_by(Improvement.created_at.desc(), Improvement.id.desc())
        .limit(1)
    )
    waiting = (
        await db.scalar(
            select(func.count()).where(
                FeedbackItem.project_id == project.id, FeedbackItem.status == "case_added"
            )
        )
    ) or 0
    open_ = any(r.status in ("running", "review") for r in rows)
    out = {
        "improvement": await _json(request, scope, latest) if latest is not None else None,
        "waitingFixes": waiting,
        "suggest": waiting >= SUGGEST_AT and not open_,
    }
    await db.commit()
    return out


@router.get("/{project_id}/improvements/{iid}")
async def get_improvement(
    project_id: str, iid: str, request: Request, scope: Scope
) -> dict[str, Any]:
    project = await scope.get(Project, project_id)
    row = await _improvement(scope, project, iid)
    if improve_run.end_if_interrupted(row):
        await scope.db.commit()
    out = await _json(request, scope, row)
    await scope.db.commit()
    return out


@router.post("/{project_id}/improvements/{iid}/retry", status_code=202)
async def retry_improvement(
    project_id: str, iid: str, request: Request, scope: Scope, _json_body: Json
) -> dict[str, Any]:
    """Try the proposal again: the improver sees what the last attempt broke."""
    app, db = request.app, scope.db
    project, row = await _locked(scope, project_id, iid)
    if improve_run.end_if_interrupted(row):
        await db.commit()
        project, row = await _locked(scope, project_id, iid)
    if not _retryable(row, _scorecard(app.state.settings, row)):
        raise HTTPException(status_code=409, detail=NOT_RETRYABLE)
    if row.attempt >= MAX_ATTEMPTS:
        raise HTTPException(status_code=409, detail=OUT_OF_TRIES)
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    if runs.busy(project.id):
        raise HTTPException(status_code=409, detail=await runs.busy_detail(db, project.id))
    others = list(
        await db.scalars(
            select(Improvement).where(
                Improvement.project_id == project.id,
                Improvement.id != row.id,
                Improvement.status.in_(("running", "review")),
            )
        )
    )
    for other in others:
        improve_run.end_if_interrupted(other)  # cut off by a restart: no run here owns it
    if any(o.status == "review" for o in others):
        raise HTTPException(status_code=409, detail=REVIEW_WAITING)
    if any(o.status == "running" for o in others):
        raise HTTPException(status_code=409, detail=runs.BUSY)
    await _refuse_stale(request, scope, project, row)
    # As at the start: the candidate renders on the latest template, so a base build left on
    # an older one would fail at the build step, after the live run and the improver are paid.
    base = await db.get(AgentVersion, row.base_version_id)
    built_on = await db.get(Build, base.build_id) if base and base.build_id else None
    if built_on is not None and not await on_latest_template(db, built_on):
        raise HTTPException(status_code=409, detail=TEMPLATE_FIRST_MESSAGE)
    capped = await _cap_reached(scope, request, project.owner_id)
    if capped:
        raise HTTPException(status_code=429, detail=capped)
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=runs.BUSY)
    try:
        row.attempt += 1
        row.status, row.stage, row.error, row.finished_at = "running", None, None, None
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    improve_run.start(app, row.id, project.id)
    out = await _json(request, scope, row)
    await db.commit()
    return out


async def _approved(db: Any, row: Improvement, number: int, sentence: str | None) -> list[str]:
    """The proposal is approved as version `number`; the items still proposed go live (they
    are the ones this version carries). Returns their ids (the caller commits)."""
    row.status, row.version_number, row.approved_at = "approved", number, _now()
    if sentence != row.sentence:
        row.sentence = sentence
    ids = await store.mark_live(db, [str(i) for i in row.feedback_ids or []], number)
    row.feedback_ids = ids
    return ids


@router.post("/{project_id}/improvements/{iid}/approve")
async def approve_improvement(
    project_id: str,
    iid: str,
    request: Request,
    scope: Scope,
    _json_body: Json,
    body: ApproveBody | None = None,
) -> dict[str, Any]:
    """Make the candidate the agent's next version, redeploy it when the agent is deployed,
    and move the feedback it fixes to live. An AI employee's next version is its base plan
    version with the new rules; it is never deployed."""
    app, db = request.app, scope.db
    project, row = await _locked(scope, project_id, iid)
    if row.status != "review":
        raise HTTPException(status_code=409, detail=NOT_IN_REVIEW)
    card = _scorecard(app.state.settings, row)
    if (blocked := _blocked_sentence(row, card)) is not None:
        raise HTTPException(status_code=409, detail=blocked)
    _blocking, warnings = _gate_failed(row, card) if row.gate_passed is not None else ([], [])
    if warnings and not (body and body.accept_warnings):
        listed = "; ".join(gate.RULE_TEXT[w] for w in warnings)
        raise HTTPException(status_code=409, detail=gate.GATE_WARNINGS.format(list=listed))
    if build_running(project.id) or project.status == "building":
        raise HTTPException(status_code=409, detail=busy_message(project.id))
    if project.id in app.state.deploys:
        raise HTTPException(status_code=409, detail=deploy.BUSY_MESSAGE)
    await _refuse_stale(request, scope, project, row)
    sentence = (body.sentence.strip() if body and body.sentence else None) or row.sentence
    base = await _employee_base(db, row)
    if base is not None:
        if row.new_rules is None or base.prd_version is None:
            await _refuse_closed(request, scope, row, NO_CANDIDATE, NO_CANDIDATE)
        previous = await versions_store.current_version(db, project.id)
        version = await versions_store.add_employee_version(
            db,
            project.id,
            project.owner_id,
            base.prd_version,
            row.new_rules,
            "improve",
            summary=sentence,
        )
        ids = await _approved(db, row, version.number, sentence)
        notice: str | None = None
        if shadow.in_use(app) and previous is not None:
            # it tries the next jobs alongside the previous version first (it can reach
            # outside), or takes the next few while Zerolag watches them
            plan = await load_plan(db, project.id, base.prd_version)
            notice = await shadow.release(
                db, app, project, previous, version, plan, row.id, row.gate_passed
            )
        else:  # no watcher (no DBOS): its jobs use the new rules from now
            await history.record_live(
                db, project.id, project.owner_id, version.number, None, "owner"
            )
        await db.commit()
        await _write_back(request, ids)
        project = await scope.get(Project, project_id)
        out = await _changes(scope, project, app.state.settings)
        out["notice"] = notice  # what happens next, for the owner (None: nothing to say)
        await db.commit()
        return out
    build = await db.get(Build, row.candidate_build_id) if row.candidate_build_id else None
    if build is None or build.status != "ready":
        await _refuse_closed(request, scope, row, NO_CANDIDATE, NO_CANDIDATE)
    build.candidate = False
    version = await versions_store.add_version(
        db, build, "improve", app.state.settings, summary=sentence, copy_cases=False
    )
    ids = await _approved(db, row, version.number, sentence)
    runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
    deployed = runtime is not None and runtime.deployed_status == "running"
    build_id = build.id
    await db.commit()  # hold no lock or connection while the agent redeploys
    await _write_back(request, ids)
    await preview.stop_preview(app, project.id)  # the next Test message starts on this build
    if deployed:
        try:
            await deploy._start_deploy(app, project.id, False, build_id=build_id)
        except deploy._NotReady:
            raise HTTPException(status_code=409, detail=deploy.NOT_READY_MESSAGE) from None
        except RuntimeUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e)) from None
    project = await scope.get(Project, project_id)
    out = await _changes(scope, project, app.state.settings)
    await db.commit()
    return out


@router.post("/{project_id}/improvements/{iid}/discard")
async def discard_improvement(
    project_id: str,
    iid: str,
    request: Request,
    scope: Scope,
    _json_body: Json,
    body: DiscardBody | None = None,
) -> dict[str, Any]:
    """Drop the proposal; its feedback goes back to the inbox."""
    db = scope.db
    _project, row = await _locked(scope, project_id, iid)
    if row.status not in ("review", "failed"):
        raise HTTPException(status_code=409, detail=NOT_DISCARDABLE)
    reason = (body.reason.strip() or None) if body and body.reason else None
    ids = [str(i) for i in row.feedback_ids or []]
    note = f"Proposal discarded: {reason}" if reason else "Proposal discarded."
    moved = await store.return_to_inbox(db, ids, note=note)
    row.status, row.stage, row.discard_reason, row.finished_at = (
        "discarded",
        None,
        reason,
        _now(),
    )
    await db.commit()
    await _write_back(request, moved)
    out = await _json(request, scope, row)
    await db.commit()
    return out
