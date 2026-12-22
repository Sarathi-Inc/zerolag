"""/api/projects/{id}/improvements: start an improvement, follow it, and approve, retry or
discard its proposal.

Open to the agent's collaborators, who act as the owner (`sharing.access`), except approve,
which is the owner's; a stranger's project or improvement is a 404. Every write is committed
before the response is sent.
"""

import logging
from datetime import UTC, datetime
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from zerolag.builder.models import Project
from zerolag.builder.routes import CurrentUser, Json
from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import FeedbackItem
from zerolag.generate import rules
from zerolag.generate.build import (
    TEMPLATE_FIRST_MESSAGE,
    build_running,
    busy_message,
    on_latest_template,
)
from zerolag.generate.models import Build
from zerolag.improve import improver, screen, store
from zerolag.improve import release as release_mod
from zerolag.improve import run as improve_run
from zerolag.improve import start as start_mod
from zerolag.improve.models import Improvement
from zerolag.proxy.limits import for_collaborator, json_for_collaborator
from zerolag.proxy.tokens import token_kw
from zerolag.scoped import OwnerScope
from zerolag.sharing.access import (
    OWNER_ONLY,
    Agent,
    AgentAccess,
    actor_id_of,
    actor_of,
    employee_helper,
    helper_job_ids,
    not_owner,
    payer_id_of,
)
from zerolag.versions import cases as saved_cases
from zerolag.versions import runs
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion
from zerolag.versions.routes import _changes

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects", tags=["improve"])

MAX_ATTEMPTS = 3
SUGGEST_AT = 3  # waiting fixes before Studio suggests an improvement
# The start's and the release's refusals (`improve.start`, `improve.release`), named here too.
IMPROVE_TEMPLATES = start_mod.IMPROVE_TEMPLATES
WRONG_TEMPLATE = start_mod.WRONG_TEMPLATE
NO_VERSION = start_mod.NO_VERSION
REVIEW_WAITING = start_mod.REVIEW_WAITING
NO_CASES = start_mod.NO_CASES
NOT_IN_REVIEW = release_mod.NOT_IN_REVIEW
HAS_REGRESSIONS = release_mod.HAS_REGRESSIONS
NO_GAIN = release_mod.NO_GAIN
STALE = release_mod.STALE
STALE_REASON = release_mod.STALE_REASON
NO_CANDIDATE = release_mod.NO_CANDIDATE
SCORECARD_UNREADABLE = release_mod.SCORECARD_UNREADABLE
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


_scorecard = release_mod.scorecard
_gate_failed = release_mod.gate_failed
_blocked_sentence = release_mod.blocked_sentence
_employee_base = release_mod.employee_base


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


async def _helper(access: AgentAccess) -> AgentAccess | None:
    return access if await employee_helper(access) else None


async def _json(
    request: Request,
    scope: OwnerScope,
    row: Improvement,
    collaborator: bool = False,
    helper: AgentAccess | None = None,
    viewer: AgentAccess | None = None,
) -> dict[str, Any]:
    """The improvement for the Studio; `collaborator`: shown to a co-editor or one of the
    agent's collaborators (limit text redacted; an outside collaborator can't approve it). `helper`: a
    collaborator on an AI employee: the owner's cases show only pass or fail, and the owner's
    feedback none. `viewer`: who it is shown to (a co-editor sees feedback on runs they didn't
    rate only as its correction and step)."""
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
    mine = [] if helper is None else [FeedbackItem.run_id.in_(helper_job_ids(helper))]
    items = (
        list(
            await db.scalars(
                select(FeedbackItem)
                .where(FeedbackItem.id.in_(ids), *mine)
                .order_by(FeedbackItem.created_at, FeedbackItem.id)
            )
        )
        if ids
        else []
    )
    if helper is not None:
        results = saved_cases.hide_results(
            results, await saved_cases.collaborator_case_ids(db, row.project_id)
        )
    if collaborator:
        results = json_for_collaborator(results)
    feedback: list[dict[str, Any]] = []
    try:
        feedback = [
            feedback_store.item_json(
                item,
                settings,
                viewer is None or feedback_store.whole_for(item, viewer.role, viewer.user.id),
                viewer is None or viewer.role == "owner",
                viewer.user.id if viewer is not None else None,
            )
            for item in items
        ]
        if collaborator:
            feedback = json_for_collaborator(feedback)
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
    # Only an outside collaborator can't approve: the owner and co-editors put it live.
    outside = collaborator if viewer is None else viewer.role == "collaborator"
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
        "error": for_collaborator(error) if collaborator else error,  # the owner's refusal
        "canApprove": row.status == "review" and blocked is None and not outside,
        "approveBlocked": for_collaborator(blocked) if collaborator else blocked,
        "canRetry": _retryable(row, card) and row.attempt < MAX_ATTEMPTS,
        "trigger": row.trigger,
        "gatePassed": row.gate_passed,
        "gateRule": row.gate_rule,
        "scorecard": card,
        # the improver's own reason when rules can't fix it: model text, shown as plain text
        "builderRequest": row.builder_request,
        "askReason": row.ask_reason,
        "releasedBy": row.released_by,
        "createdAt": _iso(row.created_at),
        "finishedAt": _iso(row.finished_at),
    }


async def _improvement(scope: OwnerScope, project: Project, iid: str) -> Improvement:
    row = await scope.get(Improvement, iid)
    if row.project_id != project.id:
        raise HTTPException(status_code=404, detail="Not found")
    return row


async def _locked(access: AgentAccess, iid: str) -> tuple[Project, Improvement]:
    """The project, locked (a build or another approval starting now waits), and the
    improvement as it now is."""
    scope, project = access.scope, access.project
    db = scope.db
    await db.refresh(project, with_for_update=True)
    row = await _improvement(scope, project, iid)
    await db.refresh(row)
    return project, row


async def _write_back(request: Request, item_ids: list[str]) -> None:
    """Tell a caller's agent the new statuses now (the sync does it otherwise)."""
    await release_mod.write_back(request.app, item_ids)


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
    return await start_mod.cap_reached(scope.db, request.app.state.settings, owner_id, _now())


# --- routes -------------------------------------------------------------------------------------


@router.post("/{project_id}/improvements", status_code=202)
async def start_improvement(
    _user: CurrentUser, _json_body: Json, access: Agent, request: Request
) -> dict[str, Any]:
    """Start an improvement in the background; poll it for its progress and proposal."""
    scope, project = access.scope, access.project
    await scope.db.commit()
    try:
        # A collaborator's improvement is theirs: like the owner's, it waits for the owner.
        started = await start_mod.start(
            request.app,
            project.id,
            actor_of(access),
            **token_kw(access.personal_token_id),
            payer_id=payer_id_of(access),  # a co-editor's Improve is on their account
        )
    except start_mod.Refused as e:
        detail = for_collaborator(e.sentence) if not_owner(access) else e.sentence
        raise HTTPException(status_code=e.status, detail=detail) from None
    row = await scope.get(Improvement, started.id)
    out = await _json(request, scope, row, not_owner(access), await _helper(access), access)
    await scope.db.commit()
    return out


@router.get("/{project_id}/improvements/latest")
async def latest_improvement(access: Agent, request: Request) -> dict[str, Any]:
    scope, project = access.scope, access.project
    db = scope.db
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
        "improvement": await _json(
            request, scope, latest, not_owner(access), await _helper(access), access
        )
        if latest is not None
        else None,
        "waitingFixes": waiting,
        "suggest": waiting >= SUGGEST_AT and not open_,
    }
    await db.commit()
    return out


@router.get("/{project_id}/improvements/{iid}")
async def get_improvement(iid: str, access: Agent, request: Request) -> dict[str, Any]:
    scope, project = access.scope, access.project
    row = await _improvement(scope, project, iid)
    if improve_run.end_if_interrupted(row):
        await scope.db.commit()
    out = await _json(request, scope, row, not_owner(access), await _helper(access), access)
    await scope.db.commit()
    return out


@router.post("/{project_id}/improvements/{iid}/retry", status_code=202)
async def retry_improvement(
    iid: str, _user: CurrentUser, _json_body: Json, access: Agent, request: Request
) -> dict[str, Any]:
    """Try the proposal again: the improver sees what the last attempt broke."""
    scope = access.scope
    app, db = request.app, scope.db
    project, row = await _locked(access, iid)
    if improve_run.end_if_interrupted(row):
        await db.commit()
        project, row = await _locked(access, iid)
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
    capped = await _cap_reached(scope, request, payer_id_of(access) or project.owner_id)
    if capped:
        detail = for_collaborator(capped) if not_owner(access) else capped
        raise HTTPException(status_code=429, detail=detail)
    if not runs.reserve(project.id):
        raise HTTPException(status_code=409, detail=runs.BUSY)
    try:
        row.attempt += 1
        row.status, row.stage, row.error, row.finished_at = "running", None, None, None
        row.builder_request = None  # a new attempt: an old request mustn't show under it
        # The owner's (or a collaborator's) Retry makes it theirs: it waits for the owner and
        # never releases by itself. A removal of an unused rule keeps its trigger (it always
        # asks anyway).
        if row.trigger != "tidy":
            row.trigger = actor_of(access)
        row.ask_reason = None
        await db.commit()
    except BaseException:
        runs.release(project.id)
        raise
    improve_run.start(
        app,
        row.id,
        project.id,
        **token_kw(access.personal_token_id),
        **improve_run.payer_kw(payer_id_of(access)),  # a co-editor's Retry is on their account
    )
    out = await _json(request, scope, row, not_owner(access), await _helper(access), access)
    await db.commit()
    return out


@router.post("/{project_id}/improvements/{iid}/approve")
async def approve_improvement(
    iid: str,
    _user: CurrentUser,
    _json_body: Json,
    access: Agent,
    request: Request,
    body: ApproveBody | None = None,
) -> dict[str, Any]:
    """Make the candidate the agent's next version, redeploy it when the agent is deployed,
    and move the feedback it fixes to live. An AI employee's next version is its base plan
    version with the new rules; it is never deployed (`improve.release`). The owner or a
    co-editor puts it live; an outside collaborator can't."""
    if access.role == "collaborator":
        raise HTTPException(status_code=403, detail=OWNER_ONLY)
    scope, project, project_id = access.scope, access.project, access.project.id
    app, db = request.app, scope.db
    row = await _improvement(scope, project, iid)  # another agent's proposal is a 404
    employee = await _employee_base(db, row) is not None
    await db.commit()
    try:
        notice = await release_mod.release(
            app,
            iid,
            actor_of(access),  # "token" for the owner's personal token, "editor" a co-editor
            bool(body and body.accept_warnings),
            sentence=(body.sentence.strip() if body and body.sentence else None) or None,
            actor_id=actor_id_of(access),
        )
    except start_mod.Refused as e:
        raise HTTPException(status_code=e.status, detail=e.sentence) from None
    db.expire_all()
    project = await scope.get(Project, project_id)
    out = await _changes(scope, project, app.state.settings)
    if employee:
        out["notice"] = notice  # what happens next, for the owner (None: nothing to say)
    await db.commit()
    return out


@router.post("/{project_id}/improvements/{iid}/discard")
async def discard_improvement(
    iid: str,
    _user: CurrentUser,
    _json_body: Json,
    access: Agent,
    request: Request,
    body: DiscardBody | None = None,
) -> dict[str, Any]:
    """Drop the proposal; its feedback goes back to the inbox."""
    scope = access.scope
    db = scope.db
    _project, row = await _locked(access, iid)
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
    out = await _json(request, scope, row, not_owner(access), await _helper(access), access)
    await db.commit()
    return out
