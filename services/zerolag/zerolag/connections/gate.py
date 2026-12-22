"""One decision for every app call an agent makes: run it now, or ask the owner.

Order (the first that applies wins):

1. a collaborator's test: ask (every call, reads too);
2. a read: run;
3. a colleague's shared connection: ask, for every write and send the share's level allows
   (checked before this). A listed draft asks the person, as on their own connection; anything
   more asks the share's approver (`tools._ask`). "Always allow" rules and the daily
   auto-limit never apply to a shared connection, so it is never more permissive than the
   person's own;
4. Delegate over a personal token, a dev token (no agent), or a risk that rules never cover
   (delete, pay): ask;
5. a send whose recipients live elsewhere (a Gmail draft): find them with the configured read;
   none found: ask;
6. no rule of this agent covers the call (connections/scopes.py): ask;
7. the agent's automatic calls in the last 24 hours reached its daily limit: ask, with a note;
8. run, recording the rule.

`app_run` and `app_propose` both use `decide`, so a batch can never do what a single call
can't. Rules only ever skip a card; nothing here can make a card's action run.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from zerolag.builder.models import Project
from zerolag.connections import approvals, scopes
from zerolag.connections.models import AppCall, Connection
from zerolag.connections.risk import Risk, call_risk
from zerolag.proxy.tokens import OUTSIDE_DELEGATE, ModelToken

DEFAULT_DAILY_LIMIT = 200
LIMIT_NOTE = "Daily limit of {n} automatic actions reached."
WINDOW = timedelta(hours=24)

# Reads a resolver's configured action: (ok, result).
Lookup = Callable[[dict, dict], Awaitable[list[str] | None]]


@dataclass(frozen=True)
class Decision:
    run: bool
    risk: str
    rule_id: str | None = None
    note: str | None = None
    # The audit row reserved for a call that runs under a rule (settled after it runs).
    call_id: str | None = None


def _args_hash(args: dict) -> str:
    canonical = json.dumps(
        args, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()


async def decide(
    sessionmaker: Any,
    token: ModelToken,
    app: str,
    action: str,
    base_risk: Risk,
    args: dict,
    *,
    helper: bool,
    lookup: Lookup | None = None,
    connection: Connection | None = None,
    shared: bool = False,
) -> Decision:
    """`connection` is the one the call would use (recorded on a reserved audit row);
    `shared`, that it is a colleague's, shared with the person."""
    risk = call_risk(app, action, base_risk, args)
    if helper:
        return Decision(False, risk)
    if risk == "read":
        return Decision(True, risk)
    if shared:
        return Decision(False, risk)
    if (
        token.agent_id is None
        or token.purpose == OUTSIDE_DELEGATE
        or risk not in scopes.STANDING_RISKS
    ):
        return Decision(False, risk)
    found: list[str] | None = None
    resolver = scopes.resolver_for(action)
    if resolver is not None:
        found = await lookup(resolver, args) if lookup is not None else None
        if not found:
            return Decision(False, risk)
    async with sessionmaker() as db:
        rule = await approvals.matching_rule(
            db, token.owner_id, token.agent_id, app, action, risk, args, found
        )
        if rule is None:
            return Decision(False, risk)
        # Count and reserve under one lock per person and agent, so calls at once can't all
        # pass the limit. Each person using a shared AI employee has the limit to themselves.
        key = f"auto_daily:{token.owner_id}:{token.agent_id}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
        limit = await db.scalar(
            select(Project.auto_daily_limit).where(Project.id == token.agent_id)
        )
        limit = DEFAULT_DAILY_LIMIT if limit is None else limit
        used = await db.scalar(
            select(func.count())
            .select_from(AppCall)
            .where(
                AppCall.owner_id == token.owner_id,
                AppCall.agent_id == token.agent_id,
                AppCall.outcome == "auto_approved",
                AppCall.created_at >= datetime.now(UTC) - WINDOW,
            )
        )
        if (used or 0) >= limit:
            return Decision(False, risk, note=LIMIT_NOTE.format(n=limit))
        call = AppCall(
            owner_id=token.owner_id,
            agent_id=token.agent_id,
            token_id=token.id,
            app=app,
            action=action,
            risk=risk,
            outcome="auto_approved",
            duration_ms=0,
            args_sha256=_args_hash(args),
            rule_id=rule.id,
            connection_id=connection.id if connection is not None else None,
            connection_owner_id=connection.owner_id if connection is not None else None,
        )
        db.add(call)
        await db.commit()
        return Decision(True, risk, rule.id, call_id=call.id)


async def settle(sessionmaker: Any, call_id: str | None, ok: bool, duration_ms: int) -> None:
    """Finish the audit row `decide` reserved: its time, and `error` if the call failed."""
    if call_id is None:
        return
    async with sessionmaker() as db:
        await db.execute(
            update(AppCall)
            .where(AppCall.id == call_id)
            .values(duration_ms=duration_ms, outcome="auto_approved" if ok else "error")
        )
        await db.commit()


# --- recipients found by a read (a Gmail draft) ------------------------------------------------

_HEADER_NAMES = frozenset(["to", "cc", "bcc"])


def _strings(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        out: list[str] = []
        for x in v:
            out.extend(_strings(x))
        return out
    if isinstance(v, dict):
        e = v.get("email") or v.get("address")
        return [e] if isinstance(e, str) else []
    return []


def recipients_in(found: Any) -> list[str]:
    """Every To, Cc and Bcc value anywhere in one draft (fields or Gmail headers), raw."""
    out: list[str] = []
    if isinstance(found, dict):
        for k, v in found.items():
            key = str(k).lower()
            if key in _HEADER_NAMES or key in ("recipient", "recipients"):
                out.extend(_strings(v))
            elif key == "headers" and isinstance(v, list):
                for h in v:
                    if isinstance(h, dict) and str(h.get("name", "")).lower() in _HEADER_NAMES:
                        out.extend(_strings(h.get("value")))
            else:
                out.extend(recipients_in(v))
    elif isinstance(found, list):
        for x in found:
            out.extend(recipients_in(x))
    return out


def find_item(result: Any, item_id: str) -> dict | None:
    """The object whose `id` is `item_id`, anywhere in a list result."""
    if isinstance(result, dict):
        if result.get("id") == item_id:
            return result
        for v in result.values():
            if (hit := find_item(v, item_id)) is not None:
                return hit
    elif isinstance(result, list):
        for x in result:
            if (hit := find_item(x, item_id)) is not None:
                return hit
    return None


def next_page(result: Any) -> str | None:
    if isinstance(result, dict):
        tok = result.get("next_page_token") or result.get("nextPageToken")
        if isinstance(tok, str) and tok:
            return tok
        for v in result.values():
            if isinstance(v, dict) and (tok := next_page(v)):
                return tok
    return None
