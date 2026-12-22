"""The approval service: create (with dedupe and limits), owner lookup, the decision state
machine, expiry and standing permissions.

The owner decides; callers pass the owner id from the Studio session. The one other answer is a
use token's with `approve`, for an AI employee task that token started (`token_decide`): the
same decision, never edited or always allowed, for a card whose `fingerprint` it was shown, and
never for paying, deleting, a browser step or an action this agent has never had approved.
A decision locks the approval row (`SELECT … FOR UPDATE`) and only moves it out of `pending`,
so a second decision is a no-op that returns the same state. Execution is the executor's job.
Arguments and results are stored encrypted with Fernet (ZEROLAG_SECRET_KEY).

Browser steps (app `browser`, from the browser run's commit gate) are approvals too, with
differences: the run performs the step itself (the executor skips them), they carry an encrypted
screenshot, they expire at the run's deadline, they are never deduplicated across runs, and they
can't be edited or always allowed.

One browser action is different: `use_login` asks whether an agent may use one of the owner's
saved logins. Approving it (or always allowing it) gives the agent a standing permission for
that one saved login (`use_login:<profile id>`), revoked from the agent's permissions list. It
is deduplicated like app actions. Standing permissions never apply to browser commits.

A card on a colleague's shared connection (Level 10, plan 4) is pinned to it (`connection_id`).
A draft there asks the person, as on their own connection; anything more is routed to the
share's approver (`approver_id`), who alone answers it (`decider`): not the person who asked,
in Zerolag or with a token (`MSG_SOMEONE_ELSE`). It is never always allowed.
"""

import base64
import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from jsonschema import exceptions as js_exceptions
from jsonschema import validators
from sqlalchemy import and_, delete, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.config import Settings
from zerolag.connections import crypto, scopes
from zerolag.connections.crypto import ConnectionsError
from zerolag.connections.models import Approval, ApprovalItem, StandingPermission
from zerolag.connections.provider import ConnectionProvider
from zerolag.connections.risk import call_risk
from zerolag.connections.scopes import Scope
from zerolag.ids import new_id
from zerolag.proxy.tokens import OUTSIDE_DELEGATE, ModelToken

MAX_ITEMS = 50
MAX_PENDING_PER_AGENT = 20
# Collaborators' cards (their tests of an AI employee) wait in their own queue per agent: they
# never take the owner's places, nor the owner theirs.
MAX_HELPER_PENDING_PER_AGENT = 10
MAX_ARGS_CHARS = 50_000
RISKS = ("read", "write", "send", "delete", "pay")
STANDING_RISKS = ("write", "send")

MSG_WAITING = "Waiting for your approval in Zerolag."
# What a collaborator testing an AI employee sees: only the owner answers approvals.
MSG_WAITING_OWNER = "Waiting for the owner to approve."
MSG_REJECTED = "You declined this action."
MSG_EXPIRED = "That approval expired."
MSG_TOO_MANY_PENDING = "This agent has too many approvals waiting."
MSG_TOO_MANY_HELPER_PENDING = (
    f"Collaborators have {MAX_HELPER_PENDING_PER_AGENT} actions waiting for the owner. "
    "Try again later."
)
MSG_TOO_MANY_ITEMS = f"An approval can hold at most {MAX_ITEMS} actions."
MSG_NO_ITEMS = "An approval needs at least one action."
MSG_NOT_FOUND = "That approval wasn't found."
MSG_PICK_ONE = "Pick at least one action to approve."
MSG_UNKNOWN_ITEM = "Some of those actions aren't part of this approval."
MSG_EDIT_UNSELECTED = "Only actions you approve can be edited."
MSG_EDIT_UNCHECKED = "That action can't be checked right now, so the edit wasn't saved."
MSG_NOT_EDITABLE = "This action can't be edited — approve or reject it as it is."
MSG_TOO_LONG = "These details are too long to approve here."
MSG_NO_AGENT = "Only an agent's actions can be always allowed."
MSG_CONFIRM_PAY = "Confirm the payment before approving it."
MSG_NO_STANDING = "Only writes and sends can be always allowed."
MSG_BAD_RISK = "That action's risk level isn't recognised."
MSG_NO_KEY = "Approvals need ZEROLAG_SECRET_KEY set."
MSG_BROWSER_NO_EDIT = "Browser steps can't be edited — approve or reject them as they are."
MSG_BROWSER_NO_STANDING = "Browser steps can't be always allowed; each one needs your approval."
# A use token answering in its own app (`token_may_decide`, `token_decide`).
MSG_IN_ZEROLAG = "This one is answered in Zerolag."
MSG_NO_APPROVE = "This token needs the approve permission for that."
MSG_CHANGED = "This action changed. Show it again before deciding."
MSG_ALREADY = "This one was already answered."
IN_ZEROLAG_RISKS = ("pay", "delete")
DECIDED_VIA_MAX = 200  # the column's length
# A card on a colleague's shared connection (Level 10, plan 4).
MSG_SOMEONE_ELSE = "Someone else approves actions on this connection."
MSG_SHARED_NO_STANDING = "Actions on a shared connection can't be always allowed."
MSG_WAITING_FOR = "Waiting for {email} to approve."
MSG_KNOWLEDGE_NO_STANDING = (
    "Knowledge saves from outside Zerolag can't be always allowed; each one needs your approval."
)

BROWSER_APP = "browser"
# Zerolag's own knowledge (an outside task's knowledge write): not a Composio app; the
# executor writes the document itself (`employees.tools.write_document`).
KNOWLEDGE_APP = "knowledge"
KNOWLEDGE_WRITE_ACTION = "KNOWLEDGE_WRITE"
USE_LOGIN = "use_login"  # may this agent use a saved login (approving grants it)

DECIDED = ("approved", "partly_approved", "rejected", "done")
APPROVED = ("approved", "partly_approved", "done")

SchemaLookup = Callable[[str, str], Awaitable[dict[str, Any] | None]]


class ApprovalError(ConnectionsError):
    """A plain sentence that is safe to show."""


@dataclass(frozen=True)
class ItemIn:
    app: str
    action: str
    risk: str
    args: dict[str, Any] = field(default_factory=dict)
    label: str = ""
    screenshot: bytes | None = None  # JPEG preview (browser steps), stored encrypted
    note: str | None = None  # why it's a card (e.g. the daily limit)


def _now() -> datetime:
    return datetime.now(UTC)


def _encrypt(plain: str, settings: Settings | None) -> str:
    try:
        return crypto.encrypt(plain, settings)
    except ConnectionsError as exc:
        raise ApprovalError(MSG_NO_KEY) from exc


def args_hash(args: dict[str, Any]) -> str:
    # Same canonical form as the app_run audit hash (connections/tools.py).
    from zerolag.connections.tools import args_hash as _hash

    return _hash(args)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _dumps_args(args: dict[str, Any]) -> str:
    """Serialised args, refused above 50,000 characters."""
    plain = _dumps(args)
    if len(plain) > MAX_ARGS_CHARS:
        raise ApprovalError(MSG_TOO_LONG)
    return plain


def item_args(item: ApprovalItem, settings: Settings | None = None) -> dict[str, Any]:
    """The item's decrypted arguments, for the owner's view and the executor."""
    return json.loads(crypto.decrypt(item.args_ciphertext, settings))


def store_result(item: ApprovalItem, result: dict, settings: Settings | None = None) -> None:
    """Keep the item's result capped at 50,000 characters and encrypted."""
    from zerolag.connections.tools import cap_result

    item.result_json = _encrypt(_dumps(cap_result(result)), settings)


def item_screenshot(item: ApprovalItem, settings: Settings | None = None) -> bytes | None:
    """The item's decrypted screenshot (JPEG), or None."""
    if item.screenshot_ciphertext is None:
        return None
    return base64.b64decode(crypto.decrypt(item.screenshot_ciphertext, settings))


def is_browser(item: ApprovalItem | ItemIn) -> bool:
    return item.app == BROWSER_APP


def is_knowledge(item: ApprovalItem | ItemIn) -> bool:
    """An outside task's knowledge write: run by the executor itself, never by an app."""
    return item.app == KNOWLEDGE_APP and item.action == KNOWLEDGE_WRITE_ACTION


# App slugs that are Zerolag's own: the tool gateway never runs or proposes them as apps.
RESERVED_APPS = (BROWSER_APP, KNOWLEDGE_APP)


def is_login_request(item: ApprovalItem | ItemIn) -> bool:
    return item.app == BROWSER_APP and item.action == USE_LOGIN


def _browser_step(item: ApprovalItem | ItemIn) -> bool:
    """A browser page step (a commit or an open): never deduped, edited or always allowed."""
    return is_browser(item) and not is_login_request(item)


def item_result(item: ApprovalItem, settings: Settings | None = None) -> dict | None:
    if item.result_json is None:
        return None
    return json.loads(crypto.decrypt(item.result_json, settings))


def _dedupe_key(items: list[tuple[str, str, str]]) -> str:
    canonical = json.dumps(sorted(items), separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def routed_elsewhere(approval: Approval) -> bool:
    """The card is answered by someone other than the person who asked: an action on a
    colleague's shared connection, routed to the share's approver."""
    return approval.approver_id is not None and approval.approver_id != approval.owner_id


def decider(user_id: str) -> Any:
    """The cards `user_id` answers: their own, unless routed to an approver, and the ones
    routed to them."""
    return or_(
        and_(Approval.owner_id == user_id, Approval.approver_id.is_(None)),
        Approval.approver_id == user_id,
    )


def viewer(user_id: str) -> Any:
    """The cards `user_id` sees: the ones they asked (waiting on someone else included) and
    the ones routed to them."""
    return or_(Approval.owner_id == user_id, Approval.approver_id == user_id)


async def get_for_viewer(db: AsyncSession, user_id: str, approval_id: str) -> Approval | None:
    return await db.scalar(select(Approval).where(Approval.id == approval_id, viewer(user_id)))


async def reroute_from(db: AsyncSession, user_id: str) -> None:
    """A named approver left the organisation: their waiting cards go to each connection's
    owner (cards on their own connections stop with the shares themselves)."""
    from zerolag.connections.models import Connection

    owner = (
        select(Connection.owner_id).where(Connection.id == Approval.connection_id).scalar_subquery()
    )
    await db.execute(
        update(Approval)
        .where(
            Approval.approver_id == user_id,
            Approval.status == "pending",
            Approval.connection_id.is_not(None),
            owner.is_not(None),
            owner != user_id,
        )
        .values(approver_id=owner)
        .execution_options(synchronize_session=False)
    )


async def card_approver(db: AsyncSession, share: Any, asker_id: str) -> str:
    """Who answers an act card asked through this share now: its approver
    (`orgs.access.connection_approver`), never the person asking (then the connection's
    owner)."""
    from zerolag.orgs.access import connection_approver

    approver_id = await connection_approver(db, share)
    return share.owner_id if approver_id == asker_id else approver_id


async def reroute_connection(db: AsyncSession, connection_id: str) -> None:
    """A connection's shares changed (its approver, a level, an audience): each waiting card
    pinned to it that someone else answers goes to whoever answers it now, from the share
    that reaches its asker (as when it was asked). Cards that no share reaches any more are
    expired by `assistant.runtime.stop_jobs_out_of_reach`, not here."""
    from zerolag.accounts.models import User
    from zerolag.orgs.access import best_connection_shares, connection_shares

    cards = (
        await db.scalars(
            select(Approval)
            .where(
                Approval.connection_id == connection_id,
                Approval.status == "pending",
                Approval.approver_id.is_not(None),
            )
            .order_by(Approval.id)
            .with_for_update()
        )
    ).all()
    for card in cards:
        asker = await db.get(User, card.owner_id)
        if asker is None:
            continue
        rows = [(s, c) for s, c in await connection_shares(db, asker) if c.id == connection_id]
        if not rows:
            continue
        share, _conn = next(iter(best_connection_shares(rows).values()))
        now = await card_approver(db, share, card.owner_id)
        if now != card.approver_id:
            card.approver_id = now
    await db.flush()


def _same_agent(agent_id: str | None):
    return Approval.agent_id.is_(None) if agent_id is None else Approval.agent_id == agent_id


async def is_outside_delegate(db: AsyncSession, token_id: str | None) -> bool:
    """True if `token_id` is a Delegate outside job's token (a personal token's task)."""
    if token_id is None:
        return False
    purpose = await db.scalar(select(ModelToken.purpose).where(ModelToken.id == token_id))
    return purpose == OUTSIDE_DELEGATE


async def _personal_token_of(db: AsyncSession, token_id: str | None) -> str | None:
    """The personal token a job's model token serves (its task's), if any. Every model token a
    job is issued, the reissued ones included, carries it."""
    if token_id is None:
        return None
    return await db.scalar(select(ModelToken.personal_token_id).where(ModelToken.id == token_id))


def _card_of_personal_token(personal_token_id: Any = None) -> Any:
    """The card was asked on a model token serving a personal token's task (that one token's
    when `personal_token_id` is given)."""
    served = (
        ModelToken.personal_token_id.is_not(None)
        if personal_token_id is None
        else ModelToken.personal_token_id == personal_token_id
    )
    return exists().where(ModelToken.id == Approval.token_id, served)


async def _same_caller(db: AsyncSession, token_id: str | None) -> Any:
    """Which pending cards a new request may share. Every Delegate job has the Assistant's
    agent id, so a Delegate outside job's card is its token's alone: it shares only its own
    token's cards, and no other request is merged onto one. A personal token's task's card is
    that personal token's alone the same way (the caller narrows it to one agent): its app may
    answer it (`token_decide`), so no routine's or other caller's ask may join it, and it joins
    none. It is keyed on the model token rows, so a job whose model token was reissued still
    finds its own card."""
    if await is_outside_delegate(db, token_id):
        return Approval.token_id == token_id
    if (personal := await _personal_token_of(db, token_id)) is not None:
        return _card_of_personal_token(personal)
    outside_card = exists().where(
        ModelToken.id == Approval.token_id, ModelToken.purpose == OUTSIDE_DELEGATE
    )
    return ~outside_card & ~_card_of_personal_token()


async def _handoff_of(db: AsyncSession, owner_id: str, token_id: str | None) -> str | None:
    """The hand-off served by the owner's active job holding `token_id`, if any (a job asks
    for approvals while it runs; the owner and status narrow it to an index)."""
    from zerolag.assistant.models import ACTIVE, AssistantJob

    if token_id is None:
        return None
    return await db.scalar(
        select(AssistantJob.handoff_id)
        .where(
            AssistantJob.owner_id == owner_id,
            AssistantJob.status.in_(ACTIVE),
            AssistantJob.token_id == token_id,
        )
        .limit(1)
    )


async def create(
    db: AsyncSession,
    *,
    owner_id: str,
    agent_id: str | None,
    token_id: str | None,
    summary: str,
    items: list[ItemIn],
    settings: Settings | None = None,
    now: datetime | None = None,
    expires_at: datetime | None = None,
    requested_by: str | None = None,
    connection_id: str | None = None,
    approver_id: str | None = None,
) -> Approval:
    """A new pending approval, or the existing pending one for the same actions and args.

    `connection_id`: the colleague's shared connection every item runs on (pinned for the
    executor); `approver_id`, who answers it (None: the person). Both are part of the match.

    `expires_at` overrides the TTL (a browser step expires at its run's deadline). Approvals
    with a browser step are never matched to an existing one: each run waits on its own.
    `requested_by`: the collaborator whose test asked (None: the owner's own). It is part of
    the match, so a collaborator's card and the owner's are never the same card.

    A card asked by a job that serves a hand-off (found by `token_id`) keeps that hand-off
    (`handoff_id`), so it can show the chain that asked; that too is part of the match.
    """
    if not items:
        raise ApprovalError(MSG_NO_ITEMS)
    if len(items) > MAX_ITEMS:
        raise ApprovalError(MSG_TOO_MANY_ITEMS)
    if any(i.risk not in RISKS for i in items):
        raise ApprovalError(MSG_BAD_RISK)
    settings = settings or Settings()
    now = now or _now()
    plains = [_dumps_args(i.args) for i in items]
    hashes = [args_hash(i.args) for i in items]
    key = _dedupe_key([(i.app, i.action, h) for i, h in zip(items, hashes, strict=True)])
    handoff_id = await _handoff_of(db, owner_id, token_id)

    # Serialise creates for one (owner, agent) so dedupe and the pending limit hold under races.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"approvals:{owner_id}:{agent_id or ''}"},
    )
    live = and_(
        Approval.owner_id == owner_id,
        _same_agent(agent_id),
        Approval.status == "pending",
        Approval.expires_at > now,
    )
    if not any(_browser_step(i) for i in items):
        existing = await db.scalar(
            select(Approval)
            .where(
                live,
                Approval.dedupe_key == key,
                Approval.requested_by.is_not_distinct_from(requested_by),
                Approval.handoff_id.is_not_distinct_from(handoff_id),
                Approval.connection_id.is_not_distinct_from(connection_id),
                Approval.approver_id.is_not_distinct_from(approver_id),
                await _same_caller(db, token_id),
            )
            .order_by(Approval.created_at)
        )
        if existing is not None:
            return existing
    helpers = requested_by is not None
    queue = Approval.requested_by.is_not(None) if helpers else Approval.requested_by.is_(None)
    waiting = await db.scalar(select(func.count()).select_from(Approval).where(live, queue))
    if helpers and (waiting or 0) >= MAX_HELPER_PENDING_PER_AGENT:
        raise ApprovalError(MSG_TOO_MANY_HELPER_PENDING)
    if not helpers and (waiting or 0) >= MAX_PENDING_PER_AGENT:
        raise ApprovalError(MSG_TOO_MANY_PENDING)

    approval = Approval(
        owner_id=owner_id,
        agent_id=agent_id,
        token_id=token_id,
        requested_by=requested_by,
        handoff_id=handoff_id,
        summary=summary,
        status="pending",
        dedupe_key=key,
        created_at=now,
        expires_at=expires_at or now + timedelta(hours=settings.approval_ttl_hours),
        edited=False,
        connection_id=connection_id,
        approver_id=approver_id,
    )
    approval.items = [
        ApprovalItem(
            position=n,
            app=i.app,
            action=i.action,
            risk=i.risk,
            label=i.label,
            args_ciphertext=_encrypt(plain, settings),
            args_sha256=h,
            screenshot_ciphertext=(
                _encrypt(base64.b64encode(i.screenshot).decode(), settings)
                if i.screenshot
                else None
            ),
            selected=True,
            edited=False,
            status="pending",
            note=i.note,
        )
        for n, (i, h, plain) in enumerate(zip(items, hashes, plains, strict=True))
    ]
    db.add(approval)
    await db.flush()
    return approval


async def get_for_owner(db: AsyncSession, owner_id: str, approval_id: str) -> Approval | None:
    return await db.scalar(
        select(Approval).where(Approval.id == approval_id, Approval.owner_id == owner_id)
    )


async def get_for_agent(
    db: AsyncSession, owner_id: str, agent_id: str | None, approval_id: str
) -> Approval | None:
    """The approval only if it belongs to this owner and was requested by this agent."""
    return await db.scalar(
        select(Approval).where(
            Approval.id == approval_id, Approval.owner_id == owner_id, _same_agent(agent_id)
        )
    )


def schema_lookup(provider: ConnectionProvider, owner_id: str) -> SchemaLookup:
    """Find an action's input schema through the provider (None when it isn't offered)."""

    async def lookup(app: str, action: str) -> dict[str, Any] | None:
        from zerolag.connections import composite

        if (comp := composite.get(app, action)) is not None:
            return comp.info.input_schema
        for info in await provider.list_actions(owner_id, app):
            if info.name == action:
                return info.input_schema or {}
        return None

    return lookup


def _check_edit(schema: dict[str, Any], args: Any, label: str) -> None:
    """Edits are allowed only on the fields the action's schema describes, then the schema
    is applied as given."""
    name = label or "this action"
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict) or not properties:
        raise ApprovalError(MSG_NOT_EDITABLE)
    if not isinstance(args, dict):
        raise ApprovalError(f"The edited details for {name} aren't valid.")
    extra = sorted(k for k in args if k not in properties)
    if extra:
        raise ApprovalError(f"The edited {extra[0]} for {name} isn't something this action takes.")
    try:
        cls = validators.validator_for(schema)
        cls.check_schema(schema)
        error = js_exceptions.best_match(cls(schema).iter_errors(args))
    except js_exceptions.SchemaError as exc:
        raise ApprovalError(MSG_EDIT_UNCHECKED) from exc
    if error is None:
        return
    where = ".".join(str(p) for p in error.absolute_path)
    if where:
        raise ApprovalError(f"The edited {where} for {name} isn't valid.")
    raise ApprovalError(f"The edited details for {name} aren't valid.")


async def decide(
    db: AsyncSession,
    owner_id: str,
    approval_id: str,
    *,
    approve: bool,
    selected: set[str] | None = None,
    edits: dict[str, dict[str, Any]] | None = None,
    confirm_pay: bool = False,
    schema_for: SchemaLookup | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    reason: str | None = None,
) -> Approval:
    """Record the decision of `owner_id`, the person who answers the card (`decider`: the
    person who asked, or the approver of a card on a shared connection). Atomic: the row is
    locked, and only `pending` moves.

    A decided approval is returned unchanged (a second decision is a no-op). An expired one is
    refused with "That approval expired." Nothing changes unless every check passes.
    """
    now = now or _now()
    approval = await db.scalar(
        select(Approval)
        .where(Approval.id == approval_id, decider(owner_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if approval is None:
        raise ApprovalError(MSG_NOT_FOUND)
    if approval.status == "expired":
        raise ApprovalError(MSG_EXPIRED)
    if approval.status != "pending":
        return approval
    if approval.expires_at <= now:
        raise ApprovalError(MSG_EXPIRED)

    items = list(
        (
            await db.scalars(
                select(ApprovalItem)
                .where(ApprovalItem.approval_id == approval.id)
                .order_by(ApprovalItem.position)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    by_id = {i.id: i for i in items}

    if not approve:
        for item in items:
            item.selected = False
            item.status = "skipped"
        approval.status = "rejected"
        approval.decided_at = now
        if reason and reason.strip():
            approval.reason_ciphertext = _encrypt(reason.strip(), settings)
        await db.flush()
        return approval

    chosen = set(by_id) if selected is None else set(selected)
    if not chosen <= set(by_id):
        raise ApprovalError(MSG_UNKNOWN_ITEM)
    if not chosen:
        raise ApprovalError(MSG_PICK_ONE)
    edits = edits or {}
    if not set(edits) <= set(by_id):
        raise ApprovalError(MSG_UNKNOWN_ITEM)
    if not set(edits) <= chosen:
        raise ApprovalError(MSG_EDIT_UNSELECTED)
    if any(is_browser(by_id[i]) for i in edits):
        raise ApprovalError(MSG_BROWSER_NO_EDIT)
    if any(by_id[i].risk == "pay" for i in chosen) and not confirm_pay:
        raise ApprovalError(MSG_CONFIRM_PAY)

    settings = settings or Settings()
    new_args: dict[str, tuple[str, str]] = {}
    for item_id, args in edits.items():
        item = by_id[item_id]
        schema = await schema_for(item.app, item.action) if schema_for else None
        if schema is None:
            raise ApprovalError(MSG_EDIT_UNCHECKED)
        _check_edit(schema, args, item.label)
        plain = _dumps_args(args)
        digest = args_hash(args)
        if digest != item.args_sha256:
            new_args[item_id] = (_encrypt(plain, settings), digest)

    for item in items:
        if item.id in chosen:
            item.selected = True
            if item.id in new_args:
                item.args_ciphertext, item.args_sha256 = new_args[item.id]
                item.edited = True
        else:
            item.selected = False
            item.status = "skipped"
    approval.edited = bool(new_args)
    approval.status = "approved" if chosen == set(by_id) else "partly_approved"
    approval.decided_at = now
    await db.flush()
    return approval


# --- answered in the firm's own app -----------------------------------------------------------


def fingerprint(approval: Approval) -> str:
    """sha256 over the items' `(id, app, action, args_sha256)` in position order: what a use
    token was shown, sent back with its decision."""
    rows = [
        [i.id, i.app, i.action, i.args_sha256]
        for i in sorted(approval.items, key=lambda i: i.position)
    ]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


async def started_only_by(db: AsyncSession, approval_id: str, token_id: str) -> bool:
    """Whether every job that asked for this approval is an AI employee task this personal token
    started (a card shared with a routine's or another caller's job stays in Zerolag)."""
    from zerolag.assistant.models import AssistantStep
    from zerolag.outside.models import EmployeeTask

    asking = set(
        (
            await db.scalars(
                select(AssistantStep.job_id).where(AssistantStep.approval_id == approval_id)
            )
        ).all()
    )
    if not asking:
        return False
    mine = await db.scalars(
        select(EmployeeTask.job_id).where(
            EmployeeTask.job_id.in_(asking),
            EmployeeTask.token_id == token_id,
            EmployeeTask.employee_id.is_not(None),
        )
    )
    return set(mine.all()) == asking


async def _approved_before(db: AsyncSession, approval: Approval, app: str, action: str) -> bool:
    """Whether this agent has had this app action approved on another card."""
    return bool(
        await db.scalar(
            select(
                exists().where(
                    ApprovalItem.approval_id == Approval.id,
                    Approval.owner_id == approval.owner_id,
                    Approval.agent_id == approval.agent_id,
                    Approval.id != approval.id,
                    Approval.status.in_(APPROVED),
                    ApprovalItem.app == app,
                    ApprovalItem.action == action,
                    ApprovalItem.selected.is_(True),
                )
            )
        )
    )


async def _stays_in_zerolag(
    db: AsyncSession, approval: Approval, settings: Settings | None
) -> bool:
    """Paying, deleting, a browser step, or an action this agent has never had approved."""
    for item in approval.items:
        if item.risk in IN_ZEROLAG_RISKS or is_browser(item):
            return True
        try:
            args = item_args(item, settings)
        except (ConnectionsError, ValueError):
            return True
        risk = call_risk(item.app, item.action, item.risk, args)  # type: ignore[arg-type]
        if risk in IN_ZEROLAG_RISKS:
            return True
    for app, action in {(i.app, i.action) for i in approval.items}:
        if not await _approved_before(db, approval, app, action):
            return True
    return False


async def _token_reason(db: AsyncSession, approval: Approval, token: Any) -> str | None:
    """The token's own refusals, read from its row now (a revoke or a lost permission counts at
    once): not `approve`, or not a card of an AI employee task it started in its reach."""
    from zerolag.outside import tokens
    from zerolag.outside.models import PersonalToken
    from zerolag.outside.permissions import has

    fresh = await db.scalar(
        select(PersonalToken)
        .where(PersonalToken.id == token.id)
        .execution_options(populate_existing=True)
    )
    if fresh is None or fresh.revoked_at is not None or fresh.expires_at <= _now():
        return MSG_NO_APPROVE
    if not has(fresh, "approve") or not has(fresh, "use"):
        return MSG_NO_APPROVE
    if routed_elsewhere(approval):  # the share's approver answers it, in Zerolag
        return MSG_SOMEONE_ELSE
    if approval.agent_id is None or not tokens.can_use(fresh, approval.owner_id, approval.agent_id):
        return MSG_NOT_FOUND
    if not await started_only_by(db, approval.id, fresh.id):
        return MSG_NOT_FOUND
    return None


async def token_may_decide(
    db: AsyncSession, approval: Approval, token: Any, settings: Settings | None = None
) -> str | None:
    """None when `token` (a personal token) may answer `approval` in its own app, else the
    sentence why not: it lacks `approve` (or was revoked), the card isn't of an AI employee task
    it started, or the card stays in Zerolag (`MSG_IN_ZEROLAG`)."""
    reason = await _token_reason(db, approval, token)
    if reason is not None:
        return reason
    if await _stays_in_zerolag(db, approval, settings):
        return MSG_IN_ZEROLAG
    return None


async def token_decide(
    db: AsyncSession,
    token: Any,
    approval_id: str,
    *,
    approve: bool,
    given_fingerprint: str,
    approver: str,
    settings: Settings | None = None,
) -> Approval:
    """A use token's answer: the Studio's `decide` (no edits, no always allow, no payment), with
    `decided_via` = "{token name} · {approver}". The row is locked first, so the first answer
    wins: a card answered already is `MSG_ALREADY`; one whose items changed is `MSG_CHANGED`."""
    await expire_due(db)
    approval = await db.scalar(
        select(Approval)
        .where(Approval.id == approval_id, Approval.owner_id == token.owner_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if approval is None:
        raise ApprovalError(MSG_NOT_FOUND)
    await db.refresh(approval, ["items"])
    reason = await _token_reason(db, approval, token)
    if reason is not None:
        raise ApprovalError(reason)
    if approval.status == "expired":
        raise ApprovalError(MSG_EXPIRED)
    if approval.status != "pending":
        raise ApprovalError(MSG_ALREADY)
    if await _stays_in_zerolag(db, approval, settings):
        raise ApprovalError(MSG_IN_ZEROLAG)
    if not hmac.compare_digest(given_fingerprint.encode(), fingerprint(approval).encode()):
        raise ApprovalError(MSG_CHANGED)
    decided = await decide(db, approval.owner_id, approval.id, approve=approve, settings=settings)
    # token names are at most 60 characters and approvers 120: within the column either way
    decided.decided_via = f"{token.name} · {approver}"[:DECIDED_VIA_MAX]
    await db.flush()
    return decided


async def expire_due(db: AsyncSession, now: datetime | None = None) -> list[str]:
    """Mark pending approvals past their expiry as expired; returns their ids.

    The UPDATE waits on a decision's row lock and re-checks `status = 'pending'`, so an approval
    decided at the same moment is left alone.
    """
    now = now or _now()
    ids = list(
        (
            await db.scalars(
                update(Approval)
                .where(Approval.status == "pending", Approval.expires_at <= now)
                .values(status="expired")
                .returning(Approval.id)
            )
        ).all()
    )
    if ids:
        await db.execute(
            update(ApprovalItem)
            .where(ApprovalItem.approval_id.in_(ids), ApprovalItem.status == "pending")
            .values(status="skipped", selected=False)
        )
    return ids


def scope_key(scope: dict) -> str:
    """The hash of a rule's scope, in the rules' unique key (`{}` for an `any` rule)."""
    canon = json.dumps(scope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


async def rules_for(
    db: AsyncSession, owner_id: str, agent_id: str, app: str, action: str
) -> list[StandingPermission]:
    """This agent's "always allow" rules for one app action."""
    return list(
        (
            await db.scalars(
                select(StandingPermission).where(
                    StandingPermission.owner_id == owner_id,
                    StandingPermission.agent_id == agent_id,
                    StandingPermission.app == app,
                    StandingPermission.action == action,
                )
            )
        ).all()
    )


def as_scope(rule: StandingPermission) -> Scope:
    return Scope(rule.scope_kind, dict(rule.scope or {}))  # type: ignore[arg-type]


async def matching_rule(
    db: AsyncSession,
    owner_id: str,
    agent_id: str | None,
    app: str,
    action: str,
    risk: str,
    args: dict | None = None,
    found: list[str] | None = None,
) -> StandingPermission | None:
    """The agent's rule that lets this write or send run without asking, if any. Never for
    pay, delete or read, a dev token, browser steps or knowledge saves. A draft send uses its
    email action's rules (`resolve_recipients.rules_of`), with `found` recipients."""
    if risk not in STANDING_RISKS or agent_id is None or app in (BROWSER_APP, KNOWLEDGE_APP):
        return None
    resolver = scopes.resolver_for(action)
    rules_action = resolver.get("rules_of", action) if resolver else action
    for rule in await rules_for(db, owner_id, agent_id, app, rules_action):
        if rule.scope_kind == "any" and rules_action != action:
            continue  # a broad email rule never covers a draft whose recipients are unknown
        if scopes.covered([as_scope(rule)], app, action, args or {}, found):
            return rule
    return None


async def allowed_by_standing(
    db: AsyncSession,
    owner_id: str,
    agent_id: str | None,
    app: str,
    action: str,
    risk: str,
    args: dict | None = None,
) -> bool:
    """True when one of the agent's rules covers this write or send."""
    return await matching_rule(db, owner_id, agent_id, app, action, risk, args) is not None


async def grant_standing(
    db: AsyncSession, owner_id: str, item_id: str, settings: Settings | None = None
) -> list[str]:
    """`grant_rule` with the item's first offered option."""
    return await grant_rule(db, owner_id, item_id, settings=settings)


async def grant_rule(
    db: AsyncSession,
    owner_id: str,
    item_id: str,
    choice: str = "default",
    settings: Settings | None = None,
) -> list[str]:
    """Always allow what the owner ticked on this approval item; the rules' ids.

    The app, action, agent and arguments come from the stored item (after the owner's edits)
    and its approval, never from the caller: the caller only picks which offered option
    ("default", "exact" or "domain"). Writes and sends only, never pay, delete or read, and
    only what `scopes.options` offers for the item's final arguments. Never on a colleague's
    shared connection."""
    row = (
        await db.execute(
            select(ApprovalItem, Approval.agent_id, Approval.connection_id)
            .join(Approval, Approval.id == ApprovalItem.approval_id)
            .where(ApprovalItem.id == item_id, Approval.owner_id == owner_id)
        )
    ).first()
    if row is None:
        raise ApprovalError(MSG_UNKNOWN_ITEM)
    item, agent_id, shared_connection = row
    if shared_connection is not None:  # a colleague's connection: every action is asked
        raise ApprovalError(MSG_SHARED_NO_STANDING)
    if is_login_request(item):
        if agent_id is None:
            raise ApprovalError(MSG_NO_AGENT)
        await grant_login(db, owner_id, agent_id, item, settings)
        return []
    if is_browser(item):
        raise ApprovalError(MSG_BROWSER_NO_STANDING)
    if item.app == KNOWLEDGE_APP:
        raise ApprovalError(MSG_KNOWLEDGE_NO_STANDING)
    if agent_id is None:
        raise ApprovalError(MSG_NO_AGENT)
    try:
        args = item_args(item, settings)
    except (ConnectionsError, ValueError) as exc:
        raise ApprovalError(MSG_NO_STANDING) from exc
    risk = call_risk(item.app, item.action, item.risk, args)  # type: ignore[arg-type]
    offered = scopes.options(item.app, item.action, risk, args)
    if not offered:
        raise ApprovalError(
            scopes.blocked_reason(item.app, item.action, risk, args) or MSG_NO_STANDING
        )
    picked = next((o for o in offered if o.choice == choice), None)
    if picked is None:
        if choice != "default":
            raise ApprovalError(MSG_NO_STANDING)
        picked = offered[0]
    ids: list[str] = []
    for sc in picked.scopes:
        key = scope_key(sc.data)
        await db.execute(
            pg_insert(StandingPermission)
            .values(
                id=new_id("spr"),
                owner_id=owner_id,
                agent_id=agent_id,
                app=item.app,
                action=item.action,
                scope_kind=sc.kind,
                scope=sc.data,
                scope_key=key,
                created_at=_now(),
            )
            .on_conflict_do_nothing()
        )
        rid = await db.scalar(
            select(StandingPermission.id).where(
                StandingPermission.owner_id == owner_id,
                StandingPermission.agent_id == agent_id,
                StandingPermission.app == item.app,
                StandingPermission.action == item.action,
                StandingPermission.scope_kind == sc.kind,
                StandingPermission.scope_key == key,
            )
        )
        if rid:
            ids.append(rid)
    return ids


async def has_login_permission(
    db: AsyncSession, owner_id: str, agent_id: str, permission: str
) -> bool:
    """True if the owner allowed this agent this saved login (`use_login:<profile id>`)."""
    return bool(await rules_for(db, owner_id, agent_id, BROWSER_APP, permission))


async def grant_login(
    db: AsyncSession,
    owner_id: str,
    agent_id: str,
    item: ApprovalItem,
    settings: Settings | None = None,
) -> bool:
    """The agent may use the saved login the item names (by name, among the owner's). False
    when that saved login is gone."""
    from zerolag.browser.models import BrowserProfile

    try:
        name = item_args(item, settings).get("profile")
    except (ConnectionsError, ValueError):
        return False
    if not isinstance(name, str):
        return False
    profile_id = await db.scalar(
        select(BrowserProfile.id).where(
            BrowserProfile.owner_id == owner_id, BrowserProfile.name == name
        )
    )
    if profile_id is None:
        return False
    await db.execute(
        pg_insert(StandingPermission)
        .values(
            owner_id=owner_id,
            agent_id=agent_id,
            app=BROWSER_APP,
            action=f"{USE_LOGIN}:{profile_id}",
            created_at=_now(),
        )
        .on_conflict_do_nothing()
    )
    return True


async def settle_login_requests(
    db: AsyncSession, owner_id: str, approval: Approval, settings: Settings | None = None
) -> None:
    """After an approval: each approved `use_login` item becomes the agent's permission for
    that saved login, and the item is done (the executor never runs browser items)."""
    if approval.status not in ("approved", "partly_approved") or approval.agent_id is None:
        return
    items = (
        await db.scalars(
            select(ApprovalItem).where(
                ApprovalItem.approval_id == approval.id,
                ApprovalItem.app == BROWSER_APP,
                ApprovalItem.action == USE_LOGIN,
                ApprovalItem.selected.is_(True),
                ApprovalItem.status == "pending",
            )
        )
    ).all()
    # Delegate over a personal token: the approval lets that one job use the login (the browser
    # checks it there) and never becomes a standing permission.
    once = await is_outside_delegate(db, approval.token_id)
    for item in items:
        if once or await grant_login(db, owner_id, approval.agent_id, item, settings):
            item.status = "ok"
        else:
            item.status = "error"
            item.error = "That website login wasn't found."
        item.started_at = _now()
    if items:
        await db.flush()


async def revoke_standing(
    db: AsyncSession, owner_id: str, agent_id: str, app: str, action: str
) -> bool:
    """Remove the agent's broad (`any`) rule for one action (the older revoke path)."""
    gone = (
        await db.scalars(
            delete(StandingPermission)
            .where(
                StandingPermission.owner_id == owner_id,
                StandingPermission.agent_id == agent_id,
                StandingPermission.app == app,
                StandingPermission.action == action,
                StandingPermission.scope_kind == "any",
            )
            .returning(StandingPermission.id)
        )
    ).all()
    await db.flush()
    return bool(gone)


async def revoke_rule(db: AsyncSession, owner_id: str, agent_id: str, rule_id: str) -> bool:
    gone = await db.scalar(
        delete(StandingPermission)
        .where(
            StandingPermission.id == rule_id,
            StandingPermission.owner_id == owner_id,
            StandingPermission.agent_id == agent_id,
        )
        .returning(StandingPermission.id)
    )
    await db.flush()
    return gone is not None


async def forget_agent(db: AsyncSession, owner_id: str, agent_id: str) -> list[str]:
    """For a deleted agent: drop its standing permissions and expire its pending approvals.
    Returns the ids of the approvals it expired."""
    await db.execute(
        delete(StandingPermission).where(
            StandingPermission.owner_id == owner_id, StandingPermission.agent_id == agent_id
        )
    )
    ids = list(
        (
            await db.scalars(
                update(Approval)
                .where(
                    Approval.owner_id == owner_id,
                    Approval.agent_id == agent_id,
                    Approval.status == "pending",
                )
                .values(status="expired")
                .returning(Approval.id)
            )
        ).all()
    )
    if ids:
        await db.execute(
            update(ApprovalItem)
            .where(ApprovalItem.approval_id.in_(ids), ApprovalItem.status == "pending")
            .values(status="skipped", selected=False)
        )
    return ids
