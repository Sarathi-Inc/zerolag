"""The Studio's Approvals API: the owner's pending and past approvals, deciding them, and the
standing "always allow" permissions.

Session only. A model token (`x-api-key` or `Bearer zlm_…`) never answers an approval, even
when a login cookie rides along: the agent being asked must not be able to approve itself.
Errors are plain sentences. Arguments are shown decrypted to the owner only.

A card on a colleague's shared connection (Level 10, plan 4) is seen by the person who asked
and by the share's approver it is routed to; only the approver answers it (the person is told
"Someone else approves actions on this connection."). The approver sees the arguments and the
asking agent's name without reaching that agent; the person's reach is checked instead. Such
a card is never always allowed, and declining it is never remembered.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.assistant.identity import KIND as ASSISTANT_KIND
from zerolag.assistant.identity import SHOWN_NAME as DELEGATE
from zerolag.assistant.identity import assistant_project_id
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.connections import approvals, scopes
from zerolag.connections.approvals import ApprovalError
from zerolag.connections.crypto import ConnectionsError
from zerolag.connections.executor import RUNNABLE, run_approved
from zerolag.connections.models import (
    AppCall,
    Approval,
    ApprovalItem,
    Connection,
    StandingPermission,
)
from zerolag.connections.risk import call_risk
from zerolag.connections.service import connection_for, provider_for
from zerolag.employees import who
from zerolag.employees.who import may_use, usable_projects
from zerolag.http import require_json
from zerolag.memory.store import propose_correction
from zerolag.outside.models import FROM_OUTSIDE, EmployeeKey, EmployeeTask, PersonalToken
from zerolag.public_api import requests as token_requests

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 600
STUCK_AFTER = timedelta(minutes=15)
MSG_SESSION_ONLY = "Only you can answer approvals."
MSG_STOPPED = "Zerolag stopped while this ran — check the app before trying again."
MSG_NOT_YOURS = "That agent isn't yours or no longer exists."
MSG_NO_PERMISSION = "That permission wasn't found."
MSG_NO_SCREENSHOT = "That step has no screenshot."
REASON_CHARS = Settings.model_fields["approval_reason_chars"].default
DEV_TOKEN = "Developer token"
DELETED_AGENT = "Deleted agent"


async def session_only(request: Request) -> None:
    auth = request.headers.get("authorization", "").strip().lower()
    if request.headers.get("x-api-key") is not None or auth.startswith("bearer zlm_"):
        raise HTTPException(status_code=403, detail=MSG_SESSION_ONLY)


router = APIRouter(
    prefix="/api",
    dependencies=[Depends(session_only), Depends(require_json)],
)

Owner = Annotated[User, Depends(current_user)]


class AlwaysAllow(BaseModel):
    item_id: str
    choice: Literal["default", "exact", "domain"] = "default"


class Decision(BaseModel):
    approve: bool
    selected: list[str] | None = Field(default=None, max_length=50)
    edits: dict[str, dict[str, Any]] | None = None
    confirm_pay: bool = False
    # Item ids (an older Studio: each item's first option) or {item_id, choice}.
    always_allow: list[str | AlwaysAllow] = Field(default_factory=list, max_length=50)
    # Why the person declined; kept (encrypted) only on a decline.
    reason: str | None = Field(default=None, max_length=REASON_CHARS)


# --- views -----------------------------------------------------------------------------------


def _shown(p: Project) -> str:
    return DELEGATE if p.kind == ASSISTANT_KIND else p.title


async def _agent_names(db: AsyncSession, user: User, approvals_: list[Approval]) -> dict:
    """The shown name of each approval's agent: the person's own, or one shared with them for
    use (an AI employee run as them asks them). The approver of a card on their shared
    connection sees the asking agent's name too, without reaching it."""
    ids = {a.agent_id for a in approvals_ if a.agent_id}
    rows = await usable_projects(db, user, ids)
    names = {p.id: _shown(p) for p in rows}
    routed = {
        a.agent_id
        for a in approvals_
        if a.agent_id and a.agent_id not in names and a.approver_id == user.id
    }
    if routed:
        for p in await db.scalars(select(Project).where(Project.id.in_(routed))):
            names[p.id] = _shown(p)
    return names


async def _shared_views(db: AsyncSession, approvals_: list[Approval]) -> dict[str, dict]:
    """For cards pinned to a colleague's shared connection: the app and its label, and the
    emails of its owner, of who answers it and of who asked. Nothing else of the connection."""
    pinned = [a for a in approvals_ if a.connection_id]
    if not pinned:
        return {}
    conns = {
        c.id: c
        for c in await db.scalars(
            select(Connection).where(Connection.id.in_({a.connection_id for a in pinned}))
        )
    }
    people = {a.owner_id for a in pinned} | {a.approver_id for a in pinned if a.approver_id}
    people |= {c.owner_id for c in conns.values()}
    emails = dict((await db.execute(select(User.id, User.email).where(User.id.in_(people)))).all())
    out: dict[str, dict] = {}
    for a in pinned:
        c = conns.get(a.connection_id)
        out[a.id] = {
            "app": c.app if c else None,
            "label": c.label if c else None,
            "owner_email": emails.get(c.owner_id) if c else None,
            "approver_email": emails.get(a.approver_id or a.owner_id),
            "requester_email": emails.get(a.owner_id),
        }
    return out


def _can_decide(a: Approval, user_id: str) -> bool:
    if a.approver_id is not None:
        return a.approver_id == user_id
    return a.owner_id == user_id


async def _remembering(db: AsyncSession, owner_id: str, approvals_: list[Approval]) -> set[str]:
    """The approvals an Assistant or AI employee job asked for outside a private thread: a
    reason given when declining one can be remembered for next time. Never a card on a
    colleague's shared connection."""
    ids = [a.id for a in approvals_ if a.connection_id is None]
    if not ids:
        return set()
    rows = await db.scalars(
        select(AssistantStep.approval_id)
        .join(AssistantJob, AssistantJob.id == AssistantStep.job_id)
        .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
        .where(
            AssistantStep.approval_id.in_(ids),
            AssistantJob.owner_id == owner_id,
            AssistantThread.private.is_(False),
            AssistantThread.helper_user_id.is_(None),
        )
    )
    return {i for i in rows.all() if i}


async def _sources(db: AsyncSession, approvals_: list[Approval]) -> dict[str, str]:
    """For approvals an outside task's job asked for: "From outside · <key or token name>",
    one query."""
    ids = [a.id for a in approvals_]
    if not ids:
        return {}
    rows = await db.execute(
        select(AssistantStep.approval_id, func.coalesce(EmployeeKey.name, PersonalToken.name))
        .join(EmployeeTask, EmployeeTask.job_id == AssistantStep.job_id)
        .outerjoin(EmployeeKey, EmployeeKey.id == EmployeeTask.key_id)
        .outerjoin(PersonalToken, PersonalToken.id == EmployeeTask.token_id)
        .where(AssistantStep.approval_id.in_(ids))
    )
    return {aid: FROM_OUTSIDE + name for aid, name in rows.all() if aid and name}


async def _chains(db: AsyncSession, owner_id: str, approvals_: list[Approval]) -> dict:
    """The chains of the hand-offs that asked for these approvals: hand-off id -> names."""
    from zerolag.handoffs.trace import chain_names

    return await chain_names(db, owner_id, [a.handoff_id for a in approvals_ if a.handoff_id])


async def _requesters(db: AsyncSession, approvals_: list[Approval]) -> dict[str, str]:
    """The collaborators whose tests asked for these approvals: user id -> email, one query."""
    ids = {a.requested_by for a in approvals_ if a.requested_by}
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.email).where(User.id.in_(ids)))
    return {uid: email for uid, email in rows.all()}


def _agent_name(a: Approval, names: dict[str, str]) -> str:
    if a.agent_id is None:
        return DEV_TOKEN
    return names.get(a.agent_id, DELETED_AGENT)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _rule_view(item: ApprovalItem, args: dict | None, agent: bool) -> dict:
    """What the card offers instead of a plain "always allow": the options' sentences, or the
    reason there are none. Only an agent's cards offer rules (never a dev token's)."""
    if args is None or approvals.is_browser(item) or item.app == approvals.KNOWLEDGE_APP:
        return {"always_allow_options": [], "always_asks": None}
    risk = call_risk(item.app, item.action, item.risk, args)  # type: ignore[arg-type]
    reason = scopes.blocked_reason(item.app, item.action, risk, args)
    if not agent:
        return {"always_allow_options": [], "always_asks": reason}
    opts = scopes.options(item.app, item.action, risk, args)
    return {
        "always_allow_options": [{"choice": o.choice, "sentence": o.sentence} for o in opts],
        "always_asks": None if opts else reason,
    }


def _item(
    item: ApprovalItem, settings, detail: bool, agent: bool = False, results: bool = True
) -> dict:
    """`results`: the viewer may see what the action returned (the person who asked; never
    a shared connection's approver, who sees the arguments and decides)."""
    out: dict[str, Any] = {
        "id": item.id,
        "position": item.position,
        "app": item.app,
        "action": item.action,
        "risk": item.risk,
        "label": item.label or item.action,
        "selected": item.selected,
        "edited": item.edited,
        "status": item.status,
        "error": item.error,
        "has_screenshot": item.screenshot_ciphertext is not None,
        "note": item.note,
    }
    if detail:
        try:
            out["args"] = approvals.item_args(item, settings)
        except (ConnectionsError, ValueError):
            out["args"] = None
        out.update(_rule_view(item, out["args"], agent))
        if results:
            try:
                out["result"] = approvals.item_result(item, settings)
            except (ConnectionsError, ValueError):
                out["result"] = None
    return out


def _dto(
    a: Approval,
    names: dict[str, str],
    remembering: set[str],
    settings,
    detail: bool = False,
    sources: dict[str, str] | None = None,
    requesters: dict[str, str] | None = None,
    chains: dict[str, list[str]] | None = None,
    shared: dict[str, dict] | None = None,
    user_id: str | None = None,
) -> dict:
    counts: dict[str, int] = {}
    for i in a.items:
        counts[i.risk] = counts.get(i.risk, 0) + 1
    # A shared connection's approver sees the arguments and decides; what ran, and where the
    # person's task came from, stay the person's.
    requester = user_id is None or a.owner_id == user_id
    return {
        "id": a.id,
        "agent_id": a.agent_id,
        "agent_name": _agent_name(a, names),
        "summary": a.summary,
        "status": a.status,
        "edited": a.edited,
        "item_count": len(a.items),
        "risk_counts": counts,
        "created_at": _iso(a.created_at),
        "expires_at": _iso(a.expires_at),
        "decided_at": _iso(a.decided_at),
        # Only an agent's own-connection cards offer "always allow".
        "items": [
            _item(
                i,
                settings,
                detail,
                a.agent_id is not None and a.connection_id is None,
                results=requester,
            )
            for i in a.items
        ],
        "remembers": a.id in remembering,
        "source": (sources or {}).get(a.id) if requester else None,
        # The collaborator who was testing when this was asked (null: the owner's own).
        "requestedByEmail": (requesters or {}).get(a.requested_by) if a.requested_by else None,
        # Names from the task's root to the agent asking, when a hand-off asked (else null).
        "chain": (chains or {}).get(a.handoff_id) if a.handoff_id else None,
        # Who answered it in their own app ("{token name} · {approver}"; null: in Zerolag).
        "decided_via": a.decided_via,
        # A card on a colleague's shared connection (else null), and whether you answer it.
        "shared_connection": (shared or {}).get(a.id),
        "can_decide": _can_decide(a, user_id) if user_id else True,
    }


async def _expire_now(db: AsyncSession) -> None:
    """The read-time check: anything past its expiry is expired before we look."""
    await approvals.expire_due(db)
    await db.flush()


# --- routes ----------------------------------------------------------------------------------


async def _listed(db: AsyncSession, owner_id: str, answering: bool = False) -> list:
    """The owner's approvals as the Approvals page lists them: Delegate's (the Assistant's)
    are answered in its own chat and counted on Home, so they are left out here. Cards routed
    to them as a shared connection's approver are listed too; `answering`: only the cards they
    answer (not their own waiting on someone else)."""
    where = [approvals.decider(owner_id) if answering else approvals.viewer(owner_id)]
    delegate = await assistant_project_id(db, owner_id)
    if delegate is not None:
        where.append(Approval.agent_id.is_distinct_from(delegate))
    return where


@router.get("/approvals")
async def list_approvals(
    request: Request, db: Db, user: Owner, status: Literal["pending", "all"] = "pending"
) -> dict:
    await _expire_now(db)
    stmt = select(Approval).where(*await _listed(db, user.id))
    if status == "pending":
        stmt = stmt.where(Approval.status == "pending")
    rows = list((await db.scalars(stmt.order_by(Approval.created_at.desc()).limit(200))).all())
    names = await _agent_names(db, user, rows)
    remembering = await _remembering(db, user.id, rows)
    settings = request.app.state.settings
    sources = await _sources(db, rows)
    requesters = await _requesters(db, rows)
    chains = await _chains(db, user.id, rows)
    shared = await _shared_views(db, rows)
    return {
        "approvals": [
            _dto(
                a,
                names,
                remembering,
                settings,
                sources=sources,
                requesters=requesters,
                chains=chains,
                shared=shared,
                user_id=user.id,
            )
            for a in rows
        ]
    }


@router.get("/approvals/count")
async def count_pending(db: Db, user: Owner) -> dict:
    await _expire_now(db)
    n = await db.scalar(
        select(func.count())
        .select_from(Approval)
        .where(*await _listed(db, user.id, answering=True), Approval.status == "pending")
    )
    await token_requests.expire(db, owner_id=user.id)
    asked = await token_requests.count_pending(db, user.id)
    return {"pending": (n or 0) + asked}


async def _owned(db: AsyncSession, owner_id: str, approval_id: str) -> Approval:
    """A card the person sees: theirs, or one routed to them as a shared connection's
    approver."""
    a = await approvals.get_for_viewer(db, owner_id, approval_id)
    if a is None:
        raise HTTPException(status_code=404, detail=approvals.MSG_NOT_FOUND)
    return a


@router.get("/approvals/{approval_id}")
async def get_approval(approval_id: str, request: Request, db: Db, user: Owner) -> dict:
    await _expire_now(db)
    a = await _owned(db, user.id, approval_id)
    await db.refresh(a)
    names = await _agent_names(db, user, [a])
    remembering = await _remembering(db, user.id, [a])
    sources = await _sources(db, [a])
    return _dto(
        a,
        names,
        remembering,
        request.app.state.settings,
        detail=True,
        sources=sources,
        requesters=await _requesters(db, [a]),
        chains=await _chains(db, user.id, [a]),
        shared=await _shared_views(db, [a]),
        user_id=user.id,
    )


@router.get("/approvals/{approval_id}/items/{item_id}/screenshot")
async def item_screenshot(
    approval_id: str, item_id: str, request: Request, db: Db, user: Owner
) -> Response:
    """A browser step's screenshot, decrypted for its owner only (session only, never a token)."""
    a = await _owned(db, user.id, approval_id)
    item = next((i for i in a.items if i.id == item_id), None)
    if item is None or item.screenshot_ciphertext is None:
        raise HTTPException(status_code=404, detail=MSG_NO_SCREENSHOT)
    try:
        jpeg = approvals.item_screenshot(item, request.app.state.settings)
    except (ConnectionsError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=MSG_NO_SCREENSHOT) from exc
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def _schema_for(request: Request, db: AsyncSession, card: Approval):
    """An edited action's schema, from the connection the card runs on: the one it is pinned
    to (a colleague's, asked as its owner), else the person's own."""

    async def lookup(app_slug: str, action: str) -> dict | None:
        if card.connection_id is not None:
            conn = await db.get(Connection, card.connection_id)
            if conn is not None and conn.app != app_slug:
                conn = None
        else:
            conn = await connection_for(db, card.owner_id, app_slug)
        if conn is None:
            return None
        provider = provider_for(request.app, conn)
        if provider is None:
            return None
        return await approvals.schema_lookup(provider, conn.owner_id)(app_slug, action)

    return lookup


def _status_for(exc: ApprovalError) -> int:
    msg = str(exc)
    if msg == approvals.MSG_NOT_FOUND:
        return 404
    if msg == approvals.MSG_EXPIRED:
        return 409
    return 400


@router.post("/approvals/{approval_id}/decision")
async def decide(
    approval_id: str,
    body: Decision,
    request: Request,
    background: BackgroundTasks,
    db: Db,
    user: Owner,
) -> dict:
    settings = request.app.state.settings
    await _expire_now(db)
    card = await _owned(db, user.id, approval_id)
    if not _can_decide(card, user.id):  # the share's approver answers it
        raise HTTPException(status_code=403, detail=approvals.MSG_SOMEONE_ELSE)
    if card.connection_id is not None and body.always_allow:
        raise HTTPException(status_code=400, detail=approvals.MSG_SHARED_NO_STANDING)
    was_pending = card.status == "pending"
    if was_pending:
        await _still_reaches(db, user, card)
    try:
        a = await approvals.decide(
            db,
            user.id,
            approval_id,
            approve=body.approve,
            selected=set(body.selected) if body.selected is not None else None,
            edits=body.edits,
            confirm_pay=body.confirm_pay,
            schema_for=_schema_for(request, db, card),
            settings=settings,
            reason=body.reason,
        )
        if body.approve and body.always_allow and a.status in RUNNABLE:
            chosen = {i.id for i in a.items if i.selected}
            for pick in body.always_allow:
                one = pick if isinstance(pick, AlwaysAllow) else AlwaysAllow(item_id=pick)
                if one.item_id not in chosen:
                    raise ApprovalError(approvals.MSG_UNKNOWN_ITEM)
                await approvals.grant_rule(db, user.id, one.item_id, one.choice, settings)
        # A saved-login request is answered here: approving it is the permission.
        await approvals.settle_login_requests(db, a.owner_id, a, settings)
    except ApprovalError as exc:
        raise HTTPException(status_code=_status_for(exc), detail=str(exc)) from exc
    await db.flush()
    if was_pending and a.status == "rejected" and a.reason_ciphertext and a.connection_id is None:
        # A declined Assistant or employee action with a reason: offer it as a correction
        # (never for a card on a colleague's shared connection).
        # Best effort in a savepoint: a failure here (e.g. embedding) never undoes the decline.
        try:
            async with db.begin_nested():
                await propose_correction(
                    db, request.app, owner_id=user.id, approval_id=a.id, reason=body.reason or ""
                )
        except Exception:
            log.exception("could not offer a declined approval's reason as a correction")
    await db.refresh(a)
    names = await _agent_names(db, user, [a])
    remembering = await _remembering(db, user.id, [a])
    dto = _dto(
        a,
        names,
        remembering,
        settings,
        sources=await _sources(db, [a]),
        requesters=await _requesters(db, [a]),
        chains=await _chains(db, user.id, [a]),
        shared=await _shared_views(db, [a]),
        user_id=user.id,
    )
    if a.status in RUNNABLE:
        # The session commits (and closes) before the response, so the runner sees the decision.
        background.add_task(run_approved, request.app, a.id)
    return dto


async def _still_reaches(db: AsyncSession, user: User, card: Approval) -> None:
    """A card from someone else's AI employee is answered only while the person still reaches
    it. Once they don't (they left the organisation, the share was withdrawn), the card
    expires, their jobs on it stop, and they are told (404 for a former member, 409 for a
    colleague whose share is gone). Checked before the card is locked for the decision.

    The approver of a card on their shared connection needn't reach the asking agent: the
    person who asked must, else the card expires and their jobs on that agent stop (409)."""
    approver = card.owner_id != user.id
    sentence = await who.refusal(db, card.owner_id if approver else user, card.agent_id)
    if sentence is None:
        return
    from zerolag.assistant import runtime as jobs
    from zerolag.browser import runs as browser_runs

    # Jobs before the card: a job ending now locks its row, then its cards (`_end`).
    await jobs.stop_jobs_out_of_reach(db, [card.owner_id])
    await browser_runs.expire_approval(db, card.id, owner_id=card.owner_id)
    await db.commit()
    if approver:
        raise HTTPException(status_code=409, detail=approvals.MSG_EXPIRED)
    raise HTTPException(status_code=409 if sentence == who.SHARED_AWAY else 404, detail=sentence)


async def _own_agent(db: AsyncSession, owner_id: str, agent_id: str) -> None:
    """The agent's owner only: its own settings (the auto limit)."""
    found = await db.scalar(
        select(Project.id).where(Project.id == agent_id, Project.owner_id == owner_id)
    )
    if found is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_YOURS)


async def _usable_agent(db: AsyncSession, user: User, agent_id: str) -> None:
    """The person's own agent, or one shared with them for use: their standing permissions
    for it are theirs (keyed on their id)."""
    if await may_use(db, user, agent_id) is None:
        raise HTTPException(status_code=404, detail=MSG_NOT_YOURS)


def _permission(
    r: StandingPermission, logins: dict[str, str], runs: dict[str, int] | None = None
) -> dict[str, Any]:
    p: dict[str, Any] = {
        "id": r.id,
        "app": r.app,
        "action": r.action,
        "created_at": _iso(r.created_at),
        "sentence": scopes.rule_sentence(r.app, r.action, approvals.as_scope(r)),
        "runs_7d": (runs or {}).get(r.id, 0),
        "broad": scopes.is_broad(r.action, r.scope_kind),  # type: ignore[arg-type]
    }
    if r.app == approvals.BROWSER_APP and r.action.startswith(approvals.USE_LOGIN + ":"):
        # Studio shows this sentence, never the saved login's id.
        name = logins.get(r.action.split(":", 1)[1])
        p["label"] = (
            f"Use your website login “{name}”" if name else "Use a website login that was deleted"
        )
        p["sentence"] = p["label"]
    return p


async def _runs(db: AsyncSession, rows: list[StandingPermission]) -> dict[str, int]:
    """How many calls each rule let run in the last 7 days."""
    ids = [r.id for r in rows]
    if not ids:
        return {}
    since = datetime.now(UTC) - timedelta(days=7)
    found = await db.execute(
        select(AppCall.rule_id, func.count())
        .where(AppCall.rule_id.in_(ids), AppCall.created_at >= since)
        .group_by(AppCall.rule_id)
    )
    return {rid: n for rid, n in found.all()}


@router.get("/agents/{agent_id}/permissions")
async def list_permissions(agent_id: str, db: Db, user: Owner) -> dict:
    """The person's own rules for this agent. Listed even once it is no longer shared with
    them (only their own rows, so they can revoke them); otherwise they need access to it."""
    rows = (
        await db.scalars(
            select(StandingPermission)
            .where(StandingPermission.owner_id == user.id, StandingPermission.agent_id == agent_id)
            .order_by(StandingPermission.app, StandingPermission.action)
        )
    ).all()
    if not rows:
        await _usable_agent(db, user, agent_id)
    logins = await _login_names(db, user.id, rows)
    runs = await _runs(db, list(rows))
    return {"permissions": [_permission(r, logins, runs) for r in rows]}


@router.get("/permissions")
async def list_all_permissions(db: Db, user: Owner) -> dict:
    """Every "always allow" of the person's agents, Delegate's (the Assistant's) and shared AI
    employees' included, in one list. Revoking stays per agent:
    `DELETE /api/agents/{agent_id}/permissions/...`."""
    found = (
        await db.execute(
            select(StandingPermission, Project.title, Project.kind)
            .join(Project, Project.id == StandingPermission.agent_id)
            .where(StandingPermission.owner_id == user.id)
            .order_by(
                # by the name shown, so Delegate sorts as "Delegate", not as its stored title
                case((Project.kind == ASSISTANT_KIND, DELEGATE), else_=Project.title),
                StandingPermission.agent_id,
                StandingPermission.app,
                StandingPermission.action,
            )
        )
    ).all()
    # The person's own agents, and ones shared with them for use (not one shared away since).
    usable = {p.id for p in await usable_projects(db, user, {r.agent_id for r, _, _ in found})}
    found = [row for row in found if row[0].agent_id in usable]
    logins = await _login_names(db, user.id, [r for r, _, _ in found])
    runs = await _runs(db, [r for r, _, _ in found])
    out = []
    for r, title, kind in found:
        name = DELEGATE if kind == ASSISTANT_KIND else title
        out.append({"agent_id": r.agent_id, "agent_name": name, **_permission(r, logins, runs)})
    return {"permissions": out}


async def _login_names(db: AsyncSession, owner_id: str, rows: list) -> dict[str, str]:
    from zerolag.browser.models import BrowserProfile

    ids = [
        r.action.split(":", 1)[1]
        for r in rows
        if r.app == approvals.BROWSER_APP and r.action.startswith(approvals.USE_LOGIN + ":")
    ]
    if not ids:
        return {}
    found = await db.execute(
        select(BrowserProfile.id, BrowserProfile.name).where(
            BrowserProfile.owner_id == owner_id, BrowserProfile.id.in_(ids)
        )
    )
    return {pid: name for pid, name in found.all()}


@router.delete("/agents/{agent_id}/permissions/{rule_id}", status_code=204)
async def revoke_rule(agent_id: str, rule_id: str, db: Db, user: Owner) -> None:
    # Only the person's own rule is ever touched, so no access to the agent is needed: a rule
    # on an AI employee no longer shared with them can still be revoked.
    if not await approvals.revoke_rule(db, user.id, agent_id, rule_id):
        raise HTTPException(status_code=404, detail=MSG_NO_PERMISSION)


class AutoLimit(BaseModel):
    limit: int = Field(ge=0, le=2000)


MSG_BAD_LIMIT = "Choose a number from 0 to 2,000."


@router.get("/agents/{agent_id}/auto-limit")
async def get_auto_limit(agent_id: str, db: Db, user: Owner) -> dict:
    await _usable_agent(db, user, agent_id)
    limit = await db.scalar(select(Project.auto_daily_limit).where(Project.id == agent_id))
    return {"limit": limit if limit is not None else 200}


@router.put("/agents/{agent_id}/auto-limit")
async def set_auto_limit(agent_id: str, request: Request, db: Db, user: Owner) -> dict:
    await _own_agent(db, user.id, agent_id)
    try:
        body = AutoLimit.model_validate(await request.json())
    except Exception as exc:
        raise HTTPException(status_code=422, detail=MSG_BAD_LIMIT) from exc
    await db.execute(
        update(Project).where(Project.id == agent_id).values(auto_daily_limit=body.limit)
    )
    return {"limit": body.limit}


@router.delete("/agents/{agent_id}/permissions/{app_slug}/{action}", status_code=204)
async def revoke_permission(agent_id: str, app_slug: str, action: str, db: Db, user: Owner) -> None:
    # The person's own rules only, like `revoke_rule`.
    if not await approvals.revoke_standing(db, user.id, agent_id, app_slug, action):
        raise HTTPException(status_code=404, detail=MSG_NO_PERMISSION)


# --- the sweep -------------------------------------------------------------------------------


async def sweep(sm: Any, now: datetime | None = None) -> None:
    """Expire approvals past their time, and fail items stuck `running` for over 15 minutes.

    A stuck item is never re-run: the action may have happened. It is judged by its own
    `started_at`, so a long batch's item that is running right now is left alone.
    """
    now = now or datetime.now(UTC)
    async with sm() as db:
        await approvals.expire_due(db, now)
        stuck = list(
            (
                await db.scalars(
                    select(ApprovalItem.id).where(
                        ApprovalItem.status == "running",
                        ApprovalItem.started_at.is_not(None),
                        ApprovalItem.started_at <= now - STUCK_AFTER,
                    )
                )
            ).all()
        )
        if stuck:
            await db.execute(
                update(ApprovalItem)
                .where(ApprovalItem.id.in_(stuck), ApprovalItem.status == "running")
                .values(status="error", error=MSG_STOPPED)
            )
            open_approvals = (
                select(ApprovalItem.approval_id)
                .where(
                    ApprovalItem.selected.is_(True),
                    ApprovalItem.status.in_(("pending", "running")),
                )
                .scalar_subquery()
            )
            touched = select(ApprovalItem.approval_id).where(ApprovalItem.id.in_(stuck))
            await db.execute(
                update(Approval)
                .where(
                    Approval.id.in_(touched),
                    Approval.id.not_in(open_approvals),
                    Approval.status.in_(RUNNABLE),
                )
                .values(status="done")
            )
        await db.commit()


async def sweep_forever(app: Any) -> None:
    while True:
        await asyncio.sleep(SWEEP_EVERY_S)
        try:
            await sweep(app.state.sessionmaker)
        except Exception as exc:  # noqa: BLE001 - keep sweeping
            log.error("approval sweep failed: %s", type(exc).__name__)
