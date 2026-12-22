"""Run the items the owner approved, each exactly once.

Task 3's decision route schedules `run_approved(app, approval_id)` as a background task after
the decision commits. Each selected item is claimed with an atomic
`UPDATE … SET status='running' WHERE status='pending'`, committed before the provider is called,
so two runners (a decision posted twice, a retry) can't both execute it. The agent's app
permission and the connection are re-checked at execution time: a permission removed since
the request fails the item with "This agent isn't allowed to use that app.", a connection that
expired with "That app needs reconnecting." When no selected item is left pending or running, the approval
ends `done`.

An item claimed by a runner that then dies stays `running`: it is never retried, because the
action may have happened. Exactly once, or not at all.

Browser steps (app `browser`) are never run here: the waiting browser run performs them itself
in its own page, and `browser.gate.wait_for_decision` closes their approval.

A card on a colleague's shared connection (Level 10, plan 4) runs on the connection it is
pinned to (`Approval.connection_id`), never one looked up again, after the share is read
again: it must still reach the person (live, the owner in their organisation) at a level that
allows the action (`orgs.access.connection_allows`), and the agent must still be one that may
use it. The provider is called as the connection's owner (`tools.execute`).

Knowledge writes (app `knowledge`, an outside task's `knowledge_write`) are Zerolag's own, not
a connected app: no app permission or connection applies. The executor writes the document
itself (`employees.tools.write_document`), which re-checks that the base is one the
employee's plan names, as of now.
"""

import logging
import time
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update

from zerolag.assistant.identity import may_use_shared
from zerolag.connections import approvals
from zerolag.connections import tools as app_tools
from zerolag.connections.crypto import ConnectionsError
from zerolag.connections.models import Approval, ApprovalItem, Connection
from zerolag.connections.risk import call_risk
from zerolag.connections.service import (
    NEEDS_RECONNECT,
    NOT_CONNECTED,
    connection_for,
    provider_for,
    refusal_for,
)
from zerolag.employees.who import refusal as access_refusal
from zerolag.orgs.access import connection_allows, connection_level
from zerolag.tools.models import ToolEvent

log = logging.getLogger(__name__)

RUNNABLE = ("approved", "partly_approved")
UNREADABLE_ARGS = "That action's details can't be read."


class _Who:
    def __init__(self, approval: Approval) -> None:
        self.approval_id = approval.id
        self.owner_id = approval.owner_id
        self.agent_id = approval.agent_id
        self.token_id = approval.token_id
        self.connection_id = approval.connection_id  # a colleague's shared connection


async def run_approved(app: Any, approval_id: str) -> None:
    """Execute the approved approval's selected, still-pending items in position order.

    Safe to call more than once and concurrently. Does nothing unless the approval is
    approved or partly approved. Never raises: failures end up on the items.
    """
    sm = app.state.sessionmaker
    try:
        async with sm() as db:
            approval = await db.get(Approval, approval_id)
            if approval is None or approval.status not in RUNNABLE:
                return
            who = _Who(approval)
            item_ids = [
                i.id
                for i in approval.items
                if i.selected and i.status == "pending" and not approvals.is_browser(i)
            ]
    except Exception as exc:  # noqa: BLE001 - a background task: log, never raise
        log.error("approval run couldn't start: %s", type(exc).__name__)
        return
    for item_id in item_ids:
        try:
            await _run_item(app, who, item_id)
        except Exception as exc:  # noqa: BLE001
            log.error("approval item run failed: %s", type(exc).__name__)
    try:
        await _finish(sm, approval_id)
    except Exception as exc:  # noqa: BLE001
        log.error("approval couldn't be closed: %s", type(exc).__name__)


async def _claim(sm: Any, item_id: str) -> bool:
    async with sm() as db:
        claimed = await db.scalar(
            update(ApprovalItem)
            .where(
                ApprovalItem.id == item_id,
                ApprovalItem.status == "pending",
                ApprovalItem.selected.is_(True),
                ApprovalItem.app != approvals.BROWSER_APP,  # the browser run performs these
            )
            .values(status="running", started_at=func.now())
            .returning(ApprovalItem.id)
        )
        await db.commit()
    return claimed is not None


async def _run_item(app: Any, who: _Who, item_id: str) -> None:
    sm = app.state.sessionmaker
    settings = app.state.settings
    if not await _claim(sm, item_id):
        return  # another runner has it, or it's no longer pending
    started = time.monotonic()
    async with sm() as db:
        item = await db.get(ApprovalItem, item_id)
        assert item is not None
        app_slug, action, risk = item.app, item.action, item.risk
        knowledge = approvals.is_knowledge(item)
        # Someone else's AI employee the person no longer reaches: nothing of theirs runs.
        away = await access_refusal(db, who.owner_id, who.agent_id)
        # The agent's app permission, as of now (dev tokens have no agent: unchanged).
        allowed = knowledge or (
            who.agent_id is None
            or await app_tools._agent_may_use(db, who.owner_id, who.agent_id, app_slug, action)
        )
        try:
            args: dict | None = approvals.item_args(item, settings)
        except (ConnectionsError, ValueError):
            args = None
        shared_refusal: str | None = None
        if who.connection_id is not None:
            conn, shared_refusal = await _shared(db, who, app_slug, action, risk, args)
            allowed = allowed or await may_use_shared(db, who.owner_id, who.agent_id)
            if who.agent_id is None:  # a developer token never uses a shared connection
                allowed = False
        else:
            conn = None if knowledge else await connection_for(db, who.owner_id, app_slug)

    ok, out = False, UNREADABLE_ARGS
    if away is not None:
        ok, out = False, away
    elif knowledge:
        if args is not None and who.agent_id is not None:
            ok, out = await _write_knowledge(app, who, args)
    elif not allowed:
        ok, out = False, app_tools.NOT_ALLOWED
    elif shared_refusal is not None:
        ok, out = False, shared_refusal
    elif args is not None:
        if sentence := refusal_for(conn):
            ok, out = False, sentence
        else:
            assert conn is not None
            provider = provider_for(app, conn)
            if provider is None:
                ok, out = False, NEEDS_RECONNECT
            else:
                ok, out = await app_tools.execute(
                    sm, who.owner_id, conn, provider, action, args, app=app
                )

    async with sm() as db:
        # Lock the row and write only while it is still `running`: an item the sweep already
        # failed ("Zerolag stopped while this ran") is never flipped back.
        item = await db.scalar(
            select(ApprovalItem)
            .where(ApprovalItem.id == item_id, ApprovalItem.status == "running")
            .with_for_update()
        )
        if item is not None:
            if ok:
                item.status = "ok"
                try:
                    approvals.store_result(item, out, settings)
                except ConnectionsError as exc:  # it ran; only the result couldn't be kept
                    log.error("approval result not stored: %s", type(exc).__name__)
            else:
                item.status = "error"
                item.error = out
        await db.commit()

    duration_ms = int((time.monotonic() - started) * 1000)
    try:
        await app_tools.record_app_call(
            sm,
            owner_id=who.owner_id,
            agent_id=who.agent_id,
            token_id=who.token_id,
            app_slug=app_slug,
            action=action,
            risk=risk,
            outcome="ok" if ok else "error",
            duration_ms=duration_ms,
            args=args or {},
            connection=conn,
        )
        if who.token_id is not None:
            async with sm() as db:
                db.add(
                    ToolEvent(
                        owner_id=who.owner_id,
                        agent_id=who.agent_id,
                        token_id=who.token_id,
                        tool=app_tools.APP_RUN,
                        status="ok" if ok else "error",
                        cost_usd=Decimal(0),
                        latency_ms=duration_ms,
                    )
                )
                await db.commit()
    except Exception as exc:  # noqa: BLE001 - the action already happened
        log.error("failed to write approval audit: %s", type(exc).__name__)


async def _shared(
    db: Any, who: _Who, app_slug: str, action: str, risk: str, args: dict | None
) -> tuple[Connection | None, str | None]:
    """The pinned shared connection and, when it may not run this item now, why: it is gone
    or not this app's, or no share reaches the person any more ("That app isn't connected."),
    or the share's level no longer allows the action (read again now, never cached)."""
    conn = await db.get(Connection, who.connection_id)
    if conn is None or conn.app != app_slug or conn.owner_id == who.owner_id:
        return None, NOT_CONNECTED
    level = await connection_level(db, who.owner_id, conn.id)
    if level is None:
        return None, NOT_CONNECTED
    call = call_risk(app_slug, action, risk, args or {})  # type: ignore[arg-type]
    if not connection_allows(level, action, call):
        return conn, app_tools.SHARED_DOESNT_ALLOW.format(app=app_tools._app_name(conn))
    return conn, None


async def _write_knowledge(app: Any, who: _Who, args: dict) -> tuple[bool, Any]:
    from zerolag.employees.tools import FAILED, write_document

    assert who.agent_id is not None
    try:
        out = await write_document(
            app,
            owner_id=who.owner_id,
            agent_id=who.agent_id,
            base=args.get("base"),
            title=args.get("title"),
            text=args.get("text"),
        )
    except Exception as exc:  # noqa: BLE001 - the item fails with a plain sentence
        log.error("knowledge write failed: %s", type(exc).__name__)
        return False, FAILED
    if out.get("ok"):
        return True, out
    return False, out.get("error") or FAILED


async def _finish(sm: Any, approval_id: str) -> None:
    """Close the approval once none of its selected items is pending or running."""
    async with sm() as db:
        open_items = await db.scalar(
            select(func.count())
            .select_from(ApprovalItem)
            .where(
                ApprovalItem.approval_id == approval_id,
                ApprovalItem.selected.is_(True),
                ApprovalItem.status.in_(("pending", "running")),
            )
        )
        if open_items:
            return
        await db.execute(
            update(Approval)
            .where(Approval.id == approval_id, Approval.status.in_(RUNNABLE))
            .values(status="done")
        )
        await db.commit()
