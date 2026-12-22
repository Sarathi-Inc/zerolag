"""Releasing an improvement: one way for the owner's Approve and for the agent's automatic
release (Level 8).

The proposal must be in review and pass the release gate (a Level 7 proposal, made before the
gate, its two rules); the gate's warnings need accepting. Nothing is released while a build or
deploy is going, or when the agent changed since the proposal was made (the proposal closes).
An AI employee's next version is its base plan with the new rules: with the watcher it starts
its shadow or canary (`autonomy.shadow.release`), without it its jobs use the new rules at
once. A built agent's candidate becomes its next version, and a deployed agent is redeployed.
`released_by` and the Changes line record who released it; the agent's own release says why.
The owner's personal token releases as the owner's side (`released_by` "owner"), and its
Changes line, deploy history and redeploy say "token"; a co-editor's release is "editor" in
all of them.
A refusal raises `improve.start.Refused`."""

import logging
from datetime import UTC, datetime
from typing import Any, NoReturn

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy import history, shadow
from zerolag.builder.models import Project
from zerolag.connections.crypto import ConnectionsError
from zerolag.employees.identity import load_plan
from zerolag.feedback import store as feedback_store
from zerolag.generate.build import build_running, busy_message
from zerolag.generate.models import Build
from zerolag.improve import gate, store
from zerolag.improve.models import RELEASERS, Improvement
from zerolag.improve.start import Refused
from zerolag.runtime import deploy, preview
from zerolag.runtime.models import AgentRuntime
from zerolag.runtime.target import RuntimeUnavailable
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

log = logging.getLogger(__name__)

NOT_IN_REVIEW = "Only a proposal waiting for review can be approved."
# A Level 7 proposal (made before the release gate) is held to these two; a Level 8 one to the
# gate (`improve.gate`): its blocking rules refuse, its other failed rules need accepting.
HAS_REGRESSIONS = "This proposal breaks saved tests that passed before, so it can't be approved."
NO_GAIN = "This proposal doesn't pass more saved tests than the live version."
STALE = "The agent changed since this proposal was made. Start a new one."
STALE_REASON = "The agent changed since this proposal was made."
NO_CANDIDATE = "This proposal's candidate is gone. Start a new one."
SCORECARD_UNREADABLE = "This proposal's scorecard can't be read. Discard it and improve again."
NO_PROPOSAL = "No such proposal."
NOT_AUTOMATIC = "It no longer releases its own improvements."
RELEASED_BY_ITSELF = "Released by itself: it met the release standard."


def _now() -> datetime:
    return datetime.now(UTC)


def scorecard(settings: Any, row: Improvement) -> dict[str, Any] | None:
    """The gate's scorecard; None before the gate ran (a Level 7 proposal) or when it can't be
    opened."""
    if row.scorecard_ciphertext is None:
        return None
    try:
        card = feedback_store.open_sealed(row.scorecard_ciphertext, settings)
    except ConnectionsError:
        return None
    return card if isinstance(card, dict) else None


def gate_failed(row: Improvement, card: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """(blocking, warnings) from the gate's failed rules; a scorecard that can't be read falls
    back to the first failed rule and the regression count."""
    failed = card.get("failed") if card is not None else None
    if not isinstance(failed, list):
        failed = [row.gate_rule] if row.gate_rule else []
        if row.regressions > 0:
            failed.append("regression")
    return gate.split_failed([str(r) for r in failed])


def blocked_sentence(row: Improvement, card: dict[str, Any] | None) -> str | None:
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
    blocking, _warnings = gate_failed(row, card)
    if blocking:
        return gate.GATE_BLOCKED.format(rule=gate.RULE_TEXT[blocking[0]])
    return None


async def employee_base(db: AsyncSession, row: Improvement) -> AgentVersion | None:
    """The proposal's base version when it is an AI employee's (no build); else None."""
    base = await db.get(AgentVersion, row.base_version_id)
    return base if base is not None and base.build_id is None else None


async def write_back(app: Any, item_ids: list[str]) -> None:
    """Tell a caller's agent the new statuses now (the sync does it otherwise)."""
    for item_id in item_ids:
        try:
            await feedback_store.write_back(app, item_id)
        except Exception:
            log.warning("couldn't write a feedback status back to an agent", exc_info=True)


async def refuse_closed(
    app: Any, db: AsyncSession, row: Improvement, reason: str, detail: str
) -> NoReturn:
    """Close this proposal (and any other open one) with `reason`, commit, and refuse."""
    moved = await store.close_stale(db, row.project_id, reason)
    if row.status != "discarded":  # a failed proposal being retried
        moved += await store.close(db, row, reason)
    await db.commit()
    await write_back(app, moved)
    raise Refused(detail)


def _releaser(actor: str, actor_id: str | None) -> str:
    """Who released it, as `released_by` keeps it: the agent itself, a co-editor (in the
    Studio, or through their own personal token: a token with an `actor_id`), else the owner
    (the owner's own token is the owner's side)."""
    if actor == "agent":
        return "agent"
    if actor == "editor" or (actor == "token" and actor_id is not None):
        return "editor"
    return "owner"


async def _approved(
    db: AsyncSession, row: Improvement, number: int, sentence: str | None, releaser: str
) -> list[str]:
    """The proposal is approved as version `number` by `releaser` (`_releaser`); the items
    still proposed go live (they are the ones this version carries). Returns their ids (the
    caller commits)."""
    row.status, row.version_number, row.approved_at = "approved", number, _now()
    row.released_by = releaser
    if sentence != row.sentence:
        row.sentence = sentence
    ids = await store.mark_live(db, [str(i) for i in row.feedback_ids or []], number)
    row.feedback_ids = ids
    return ids


async def release(
    app: Any,
    improvement_id: str,
    actor: str,
    accept_warnings: bool,
    *,
    sentence: str | None = None,
    actor_id: str | None = None,
) -> str | None:
    """Release the proposal (see the module). `sentence` replaces the proposal's own (the
    owner may edit it). Returns what happens next for an AI employee (its shadow or canary),
    else None. Raises `Refused`. `actor` "editor": a co-editor put it live (`actor_id`, named
    on its Changes line); it is released by "editor" and theirs in the deploy history."""
    if actor not in (*RELEASERS, "token"):  # a caller's bug, never a person's choice
        raise ValueError(f"unknown releaser {actor!r}")
    settings = app.state.settings
    by_itself: dict[str, Any] = {
        "actor": actor,
        "reason": RELEASED_BY_ITSELF if actor == "agent" else None,
    }
    if actor_id is not None:  # passed only when set
        by_itself["actor_id"] = actor_id
    live_actor = actor  # who moved it, in the deploy history
    async with app.state.sessionmaker() as db:
        found = await db.get(Improvement, improvement_id)
        if found is None:
            raise Refused(NO_PROPOSAL, 404)
        # the project locked first (a build or another approval starting now waits), then the
        # proposal as it now is
        project = await db.get(Project, found.project_id, with_for_update=True)
        if project is None:
            raise Refused(NO_PROPOSAL, 404)
        row = await db.get(Improvement, improvement_id, populate_existing=True)
        assert row is not None
        if row.status != "review":
            raise Refused(NOT_IN_REVIEW)
        if actor == "agent":
            from zerolag.autonomy import decide  # it calls this module

            # a pause or a demotion since the decision wins (read under the project lock)
            if not await decide.may_release_itself(db, project.id):
                raise Refused(NOT_AUTOMATIC)
        card = scorecard(settings, row)
        if (blocked := blocked_sentence(row, card)) is not None:
            raise Refused(blocked)
        _blocking, warnings = gate_failed(row, card) if row.gate_passed is not None else ([], [])
        if warnings and not accept_warnings:
            listed = "; ".join(gate.RULE_TEXT[w] for w in warnings)
            raise Refused(gate.GATE_WARNINGS.format(list=listed))
        if build_running(project.id) or project.status == "building":
            raise Refused(busy_message(project.id))
        if project.id in app.state.deploys:
            raise Refused(deploy.BUSY_MESSAGE)
        current = await versions_store.current_version(db, project.id)
        if current is None or current.id != row.base_version_id:
            await refuse_closed(app, db, row, STALE_REASON, STALE)
        sentence = sentence or row.sentence
        base = await employee_base(db, row)
        if base is not None:
            if row.new_rules is None or base.prd_version is None:
                await refuse_closed(app, db, row, NO_CANDIDATE, NO_CANDIDATE)
            assert row.new_rules is not None and base.prd_version is not None
            version = await versions_store.add_employee_version(
                db,
                project.id,
                project.owner_id,
                base.prd_version,
                row.new_rules,
                "improve",
                summary=sentence,
                **by_itself,
            )
            ids = await _approved(db, row, version.number, sentence, _releaser(actor, actor_id))
            notice: str | None = None
            if shadow.in_use(app) and current is not None:
                # it tries the next jobs alongside the previous version first (it can reach
                # outside), or takes the next few while Zerolag watches them
                plan = await load_plan(db, project.id, base.prd_version)
                notice = await shadow.release(
                    db, app, project, current, version, plan, row.id, row.gate_passed, live_actor
                )
            else:  # no watcher (no DBOS): its jobs use the new rules from now
                await history.record_live(
                    db, project.id, project.owner_id, version.number, None, live_actor
                )
            await db.commit()
            await write_back(app, ids)
            return notice
        build = await db.get(Build, row.candidate_build_id) if row.candidate_build_id else None
        if build is None or build.status != "ready":
            await refuse_closed(app, db, row, NO_CANDIDATE, NO_CANDIDATE)
        assert build is not None
        build.candidate = False
        version = await versions_store.add_version(
            db, build, "improve", settings, summary=sentence, copy_cases=False, **by_itself
        )
        ids = await _approved(db, row, version.number, sentence, _releaser(actor, actor_id))
        runtime = await db.scalar(select(AgentRuntime).where(AgentRuntime.project_id == project.id))
        deployed = runtime is not None and runtime.deployed_status == "running"
        project_id, build_id = project.id, build.id
        await db.commit()  # hold no lock or connection while the agent redeploys
    await write_back(app, ids)
    await preview.stop_preview(app, project_id)  # the next Test message starts on this build
    if deployed:
        # "owner" is the default (the owner's redeploy is called as it always was)
        moved_by = {} if live_actor == "owner" else {"actor": live_actor}
        try:
            await deploy._start_deploy(app, project_id, False, build_id=build_id, **moved_by)
        except deploy._NotReady:
            raise Refused(deploy.NOT_READY_MESSAGE) from None
        except RuntimeUnavailable as e:
            raise Refused(str(e), 503) from None
    return None
