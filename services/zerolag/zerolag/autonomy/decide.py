"""Deciding a proposal the agent made by itself (Level 8): release it, or ask the owner.

When an improvement the agent started reaches review (`after_review`), an agent at Automatic
(mode Earned, improving by itself allowed) releases it when it passed the release gate and
nothing on the always-ask list applies (`ask_reason`): the change learned from callers'
feedback, a collaborator shaped it (their feedback or saved tests), its rules are about
actions that reach outside or about approvals, the scorer
disagrees with the owner's own ratings (the owner is also told the scorer needs a look), or it
changes too many rules. Otherwise it waits for the owner with a "needs you" notice naming why
(and `ask_reason` set: a proposal of the agent's in review without one is undecided, and the
loop decides it on its next tick).
An improvement the owner or a collaborator started always waits for the owner.

Automatic release goes through the owner's Approve code (`improve.release`), which locks the
agent and refuses when the proposal is no longer in review or the agent changed since: the
owner's own action wins, and the agent only logs it.

`promote_if_ready`: after `AUTOMATIC_CLEAN_RELEASES` clean releases in a row, with enough
proof (`gate.ready_for_automatic`), an Earned agent rises to Automatic."""

import logging
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy import notices
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.models import AgentAutonomy
from zerolag.autonomy.tidy import TIDY_SENTENCE
from zerolag.builder.change import held_for_deploy
from zerolag.builder.models import Project
from zerolag.employees.identity import NotAnEmployee, load_plan
from zerolag.feedback.models import FeedbackItem
from zerolag.generate.rules import rule_items
from zerolag.improve import gate
from zerolag.improve import release as release_mod
from zerolag.improve.models import PEOPLE, Improvement
from zerolag.improve.start import Refused
from zerolag.versions.models import AgentChange, AgentVersion, SavedCase

log = logging.getLogger(__name__)

# Rules about these actions reach outside the agent: such a change always asks.
OUTSIDE_WORDS = (
    "send",
    "email",
    "pay",
    "buy",
    "refund",
    "delete",
    "remove",
    "post",
    "publish",
    "transfer",
)
# Their irregular forms and spellings, matched as well.
OUTSIDE_FORMS = ("sent", "paid", "bought", "e-mail")
_OUTSIDE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in OUTSIDE_WORDS + OUTSIDE_FORMS) + r")", re.IGNORECASE
)

FROM_CALLERS = "It learned from your users' feedback, not yours."
FROM_COLLABORATORS = (
    "A collaborator shaped this change (their feedback, saved tests or version), not you. "
    "Editing or removing a collaborator's saved test makes it yours."
)
FROM_TOKENS = (
    "One of your AI tools shaped this change through a personal token (its feedback, saved "
    "tests or version), not you in Zerolag. Editing or removing its saved test makes it yours."
)
OUTSIDE = "Its rules are about actions that reach outside or about approvals."
SCORER = "The scorer disagrees with your own ratings."
TOO_BIG = "It changes too many rules."
UNDEPLOYED_CHANGE = "Its newest plan change isn't deployed yet, so it asks you first."
# Not on the always-ask list, but an agent at Automatic still asks then:
PAUSED = "Improving by itself is paused, so it asks before every change."
NOT_STANDARD = "It doesn't meet the release standard: {rule}."
AT_SUGGEST = "Agents at Suggest ask before every change."
NOT_RELEASED = "It couldn't be released by itself: {sentence}"
NOT_READY = (
    "It needs at least 3 of your own ratings checked, 3 core tests and 5 hidden tests before it "
    "releases its changes by itself."
)
NO_RUNNER = "Zerolag's background runner is off, so it asks before every change."
UNEXPECTED = "Something went wrong while it was releasing this change, so it asks you instead."


def ready_to_release(card: dict[str, Any] | None) -> bool:
    """Enough proof on this proposal's own scorecard to release it without the owner: at least
    3 of the owner's ratings actually checked, 3 core and 5 hidden tests (`gate`)."""
    return card is not None and gate.ready_for_automatic(card)


RELEASED_TITLE = "{name} released v{n} by itself"
RELEASED_BODY = (
    "It learned: {sentence}. It passed every release check. Zerolag is watching it on real "
    "runs; undo it in Zerolag if you want."
)
NEEDS_YOU_TITLE = "{name} has a change waiting for you"
JUDGE_CHECK_TITLE = "{name}'s scorer needs a look"
JUDGE_CHECK_BODY = (
    "The scorer that grades {name}'s replies disagrees with your own ratings, so {name} asks "
    "before releasing its changes. Look over your ratings and its saved tests."
)
PROMOTED_TITLE = "{name} now releases its own improvements"
PROMOTED_BODY = (
    "It passed 3 releases in a row. It still asks about changes on the always-ask list, and "
    "goes back to asking after any rollback."
)


def _failed(card: dict[str, Any] | None, row: Improvement) -> list[str]:
    failed = card.get("failed") if card is not None else None
    if isinstance(failed, list):
        return [str(r) for r in failed]
    return [row.gate_rule] if row.gate_rule else []


async def _app_names(db: AsyncSession, row: Improvement) -> list[str]:
    """What an AI employee reaches outside itself, lowercased: the apps it is granted (its
    base version's plan) and the agents on its Can ask list; none for a built agent."""
    from zerolag.handoffs import members

    base = await db.get(AgentVersion, row.base_version_id)
    if base is None or base.build_id is not None or base.prd_version is None:
        return []
    try:
        plan = await load_plan(db, row.project_id, base.prd_version)
    except NotAnEmployee:
        return []
    names = []
    for grant in plan.apps:
        names += [grant.app, grant.app.replace("_", " ")]
    for member in await members.members_for(db, row.owner_id, row.project_id):
        names.append(" ".join(member.name.lower().split()))
    return [n for n in names if n]


def _reaches_outside(text: str, apps: list[str]) -> bool:
    low = text.lower()
    return bool(_OUTSIDE.search(text)) or "approv" in low or any(a in low for a in apps)


async def _shaped_by(db: AsyncSession, row: Improvement, ids: list[str], who: str) -> bool:
    """`who` ("collaborator", or "token" for the owner's personal token) shaped what it
    learned or how it is judged: their feedback behind it, a saved case of theirs (added,
    edited or accepted by them), its base version made by them (a plan they approved or a
    rebuild), or a saved case they changed or removed since the last version that wasn't
    theirs."""
    if ids and await db.scalar(
        select(FeedbackItem.id).where(FeedbackItem.id.in_(ids), FeedbackItem.source == who).limit(1)
    ):
        return True
    if await db.scalar(
        select(SavedCase.id)
        .where(SavedCase.project_id == row.project_id, SavedCase.source == who)
        .limit(1)
    ):
        return True
    made = select(AgentChange.actor, AgentChange.created_at).where(
        AgentChange.project_id == row.project_id, AgentChange.kind == "version"
    )
    base = await db.get(AgentVersion, row.base_version_id)
    if base is not None:
        by = await db.scalar(
            made.with_only_columns(AgentChange.actor)
            .where(AgentChange.version_number == base.number)
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
        if by == who:
            return True
    since = await db.scalar(
        made.with_only_columns(AgentChange.created_at)
        .where(AgentChange.actor != who)
        .order_by(AgentChange.created_at.desc())
        .limit(1)
    )
    changed = select(AgentChange.id).where(
        AgentChange.project_id == row.project_id,
        AgentChange.actor == who,
        AgentChange.kind.in_(("case_added", "case_edited", "case_removed")),
    )
    if since is not None:
        changed = changed.where(AgentChange.created_at >= since)
    return await db.scalar(changed.limit(1)) is not None


async def ask_reason(db: AsyncSession, row: Improvement, card: dict[str, Any] | None) -> str | None:
    """Why this proposal must ask even at Automatic (the always-ask list), or None. Removing
    a rule nobody needed (`tidy`) always asks, and so does any release while a plan change waits
    for the owner to redeploy it."""
    if await held_for_deploy(db, row.project_id):
        return UNDEPLOYED_CHANGE
    if row.trigger == "tidy":
        return TIDY_SENTENCE
    ids = [str(i) for i in row.feedback_ids or []]
    if ids:
        caller = await db.scalar(
            select(FeedbackItem.id)
            # a send-back from another of the owner's agents counts as a caller's rating
            .where(FeedbackItem.id.in_(ids), FeedbackItem.source.in_(("caller", "handoff")))
            .limit(1)
        )
        if caller is not None:
            return FROM_CALLERS
    if await _shaped_by(db, row, ids, "collaborator"):
        return FROM_COLLABORATORS
    if await _shaped_by(db, row, ids, "token"):
        return FROM_TOKENS
    old_items, new_items = rule_items(row.old_rules or ""), rule_items(row.new_rules or "")
    # added or edited text, and text removed or edited away (dropping an approval rule asks too)
    changed = [t for t in new_items if t not in set(old_items)]
    changed += [t for t in old_items if t not in set(new_items)]
    apps = await _app_names(db, row)
    if any(_reaches_outside(t, apps) for t in changed):
        return OUTSIDE
    failed = _failed(card, row)
    if "anchors" in failed:
        return SCORER
    if "size" in failed:
        return TOO_BIG
    return None


async def _name(db: AsyncSession, project_id: str) -> str:
    return await db.scalar(select(Project.title).where(Project.id == project_id)) or "Your agent"


async def _ask(db: AsyncSession, settings: Any, row: Improvement, name: str, reason: str) -> None:
    """The proposal waits for the owner: `ask_reason` set (it marks the proposal decided) and a
    `needs_you` notice. The caller commits."""
    row.ask_reason = reason
    await notices.add(
        db,
        row.owner_id,
        row.project_id,
        "needs_you",
        NEEDS_YOU_TITLE.format(name=name),
        reason,
        True,
        settings=settings,
    )


async def undecided(db: AsyncSession, project_id: str) -> str | None:
    """The agent's own proposal in review that was never decided (its decision was cut off by
    a shutdown or a restart), or None."""
    return await db.scalar(
        select(Improvement.id)
        .where(
            Improvement.project_id == project_id,
            Improvement.status == "review",
            Improvement.trigger.not_in(PEOPLE),
            Improvement.ask_reason.is_(None),
        )
        .limit(1)
    )


async def may_release_itself(db: AsyncSession, project_id: str) -> bool:
    """At Automatic, mode Earned, and improving by itself allowed (read under the caller's
    lock)."""
    auto = await db.get(AgentAutonomy, project_id, populate_existing=True)
    return (
        auto is not None
        and auto.standing == "automatic"
        and auto.mode == "earned"
        and await autonomy_store.improvements_allowed(db, project_id)
    )


async def _ask_if_undecided(app: Any, improvement_id: str, name: str, reason: str) -> None:
    """Leave a proposal still in review and undecided for the owner, with `reason`."""
    async with app.state.sessionmaker() as db:
        row = await db.get(Improvement, improvement_id, with_for_update=True)
        if row is not None and row.status == "review" and row.ask_reason is None:
            await _ask(db, app.state.settings, row, name, reason)
        await db.commit()


async def after_review(app: Any, improvement_id: str) -> None:
    """The agent's own proposal reached review: release it or ask (see the module). An
    unexpected error leaves it for the owner (decided), so the loop doesn't retry it every
    tick."""
    try:
        await _after_review(app, improvement_id)
    except Exception:
        log.exception("improvement %s couldn't be decided", improvement_id)
        try:
            async with app.state.sessionmaker() as db:
                row = await db.get(Improvement, improvement_id)
                pid = row.project_id if row is not None else None
                await db.commit()
            if pid is not None:
                async with app.state.sessionmaker() as db:
                    name = await _name(db, pid)
                    await db.commit()
                await _ask_if_undecided(app, improvement_id, name, UNEXPECTED)
        except Exception:
            log.exception("improvement %s couldn't be left for the owner", improvement_id)


async def _after_review(app: Any, improvement_id: str) -> None:
    settings = app.state.settings
    async with app.state.sessionmaker() as db:
        row = await db.get(Improvement, improvement_id)
        if (
            row is None
            or row.status != "review"
            or row.trigger in PEOPLE  # started by a person: it waits for the owner
            or row.ask_reason is not None  # already decided
        ):
            await db.commit()
            return
        pid, owner_id = row.project_id, row.owner_id
        name = await _name(db, pid)
        auto = await db.get(AgentAutonomy, pid)
        standing = auto.standing if auto is not None else "suggest"
        mode = auto.mode if auto is not None else "earned"
        allowed = await autonomy_store.improvements_allowed(db, pid)
        card = release_mod.scorecard(settings, row)
        reason = await ask_reason(db, row, card)
        failed = _failed(card, row)
        if "anchors" in failed:
            await notices.add(
                db,
                owner_id,
                pid,
                "judge_check",
                JUDGE_CHECK_TITLE.format(name=name),
                JUDGE_CHECK_BODY.format(name=name),
                True,
                settings=settings,
            )
        automatic = standing == "automatic" and mode == "earned"
        if automatic and reason is None:
            from zerolag.autonomy import loop  # it starts improvements, which import this

            if not allowed:
                reason = PAUSED
            elif not loop.in_use(app):  # nothing automatic happens without DBOS
                reason = NO_RUNNER
            elif not row.gate_passed:
                first = row.gate_rule or (failed[0] if failed else None)
                rule = gate.RULE_TEXT.get(first or "", "it didn't pass the release gate")
                reason = NOT_STANDARD.format(rule=rule)
            elif not ready_to_release(card):
                reason = NOT_READY
        if not automatic or reason is not None:
            await _ask(db, settings, row, name, reason or AT_SUGGEST)
            await db.commit()
            return
        await db.commit()
    try:
        await release_mod.release(app, improvement_id, "agent", False)
    except Exception as e:
        if not isinstance(e, Refused):
            log.exception("automatic release of %s failed", improvement_id)
            await _ask_if_undecided(app, improvement_id, name, UNEXPECTED)
            return
        # the owner moved first (the proposal is closed or released: their move stands), or it
        # can't be released now (busy, demoted, unreadable): then it waits for the owner
        log.info("automatic release of %s refused: %s", improvement_id, e.sentence)
        async with app.state.sessionmaker() as db:
            row = await db.get(Improvement, improvement_id, with_for_update=True)
            if row is not None and row.status == "review" and row.ask_reason is None:
                await _ask(db, settings, row, name, NOT_RELEASED.format(sentence=e.sentence))
            await db.commit()
        return
    async with app.state.sessionmaker() as db:
        row = await db.get(Improvement, improvement_id)
        if row is not None and row.status == "approved":
            sentence = (row.sentence or "").strip().rstrip(".") or "a new rule"
            await notices.add(
                db,
                owner_id,
                pid,
                "released",
                RELEASED_TITLE.format(name=name, n=row.version_number),
                RELEASED_BODY.format(sentence=sentence),
                True,
                settings=settings,
            )
        await db.commit()


async def promote_if_ready(
    db: AsyncSession, project_id: str, now: datetime, *, settings: Any = None
) -> bool:
    """Rise to Automatic after `AUTOMATIC_CLEAN_RELEASES` clean releases, with mode Earned,
    improving by itself allowed, and enough proof in the last released proposal's scorecard.
    True when it rose; the caller commits."""
    project = await db.get(Project, project_id)
    if project is None:
        return False
    row = await autonomy_store.ensure_row(db, project_id, project.owner_id)
    if (
        row.standing == "automatic"
        or row.mode != "earned"
        or row.clean_releases < autonomy_store.AUTOMATIC_CLEAN_RELEASES
        or not await autonomy_store.improvements_allowed(db, project_id)
    ):
        return False
    last = await db.scalar(
        select(Improvement)
        .where(
            Improvement.project_id == project_id,
            Improvement.status == "approved",
            Improvement.scorecard_ciphertext.is_not(None),
        )
        .order_by(Improvement.approved_at.desc().nulls_last(), Improvement.created_at.desc())
        .limit(1)
    )
    card = release_mod.scorecard(settings, last) if last is not None else None
    if card is None or not gate.ready_for_automatic(card):
        return False
    row.standing = "automatic"
    await notices.add(
        db,
        project.owner_id,
        project_id,
        "promoted",
        PROMOTED_TITLE.format(name=project.title),
        PROMOTED_BODY,
        False,
        settings=settings,
    )
    await db.flush()
    log.info("%s rose to Automatic at %s", project_id, now.isoformat())
    return True
