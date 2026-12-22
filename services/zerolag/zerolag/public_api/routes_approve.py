"""Approvals answered in the firm's own app: `POST /v1/approvals/{id}/decision` for a use token
with `approve` (the same answer at `/employees/<slug>/v1/approvals/{id}/decision` and as the
`/mcp` tool `decide_approval`).

The token answers only the cards of AI employee tasks it started, as shown to it in the task's
view (`approval`, with its `fingerprint`): `{"approve": bool, "fingerprint": str, "approver":
str}`, where `approver` names the person who decided in the app. It is the Studio's decision
(`approvals.decide`) with no edits, no "always allow" and no payment; paying, deleting, browser
steps and actions this agent has never had approved stay in Zerolag (`approvals.
token_may_decide`). The first answer wins: the Studio may still answer the same card. The
decision records `decided_via` = "{token name} · {approver}", and the token's audit event names
the approver ("Approved by asha@firm.com", `detail_of`).

The agent can never reach this: it isn't one of its tools, and nothing it writes is read here
but the arguments it proposed, shown back as untrusted data. An approved card runs after the
decision is committed (`run_later`), as the Studio's does.
"""

import asyncio
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from zerolag.connections import approvals
from zerolag.connections.approvals import ApprovalError
from zerolag.connections.executor import RUNNABLE, run_approved
from zerolag.connections.models import Approval
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import PersonalToken
from zerolag.outside.routes import _headers
from zerolag.outside.tasks import _one_line
from zerolag.public_api import views
from zerolag.public_api.body import json_body
from zerolag.public_api.core import STATE_DETAIL, STATE_PROJECT, Ctx, call

DECIDE = "decide_approval"
APPROVER_MAX = 120
FINGERPRINT_MAX = 200
FIELDS = frozenset({"approve", "fingerprint", "approver"})
BAD_DECISION = (
    'Send {"approve": true or false, "fingerprint": …, "approver": …} (who decided, 1 to 120 '
    "characters). Edits and always allow are made in Zerolag."
)
STATUSES = {
    approvals.MSG_NOT_FOUND: 404,
    approvals.MSG_NO_APPROVE: 403,
    approvals.MSG_IN_ZEROLAG: 403,
    approvals.MSG_SOMEONE_ELSE: 403,  # a card on a shared connection: its approver answers
    approvals.MSG_EXPIRED: 409,
    approvals.MSG_ALREADY: 409,
    approvals.MSG_CHANGED: 409,
}

_running: set[asyncio.Task[None]] = set()  # strong references while an approved card runs


def parse(body: Any) -> tuple[bool, str, str]:
    """`(approve, fingerprint, approver)` from a decision body, else a 422 with BAD_DECISION.
    Any other field (edits, always_allow, selected, confirm_pay) is refused, not ignored."""
    if not isinstance(body, dict) or set(body) != FIELDS:
        raise OutsideRefused(422, BAD_DECISION)
    approve, given, approver = body["approve"], body["fingerprint"], body["approver"]
    if not isinstance(approve, bool) or not isinstance(given, str) or not isinstance(approver, str):
        raise OutsideRefused(422, BAD_DECISION)
    approver = _one_line(approver)
    if not approver or len(approver) > APPROVER_MAX or len(given) > FINGERPRINT_MAX:
        raise OutsideRefused(422, BAD_DECISION)
    return approve, given, approver


async def decide(
    db: AsyncSession, settings: Any, token: PersonalToken, approval_id: str, body: Any
) -> Approval:
    """The token's decision on its session (the caller commits). Raises OutsideRefused."""
    approve, given, approver = parse(body)
    try:
        return await approvals.token_decide(
            db,
            token,
            approval_id,
            approve=approve,
            given_fingerprint=given,
            approver=approver,
            settings=settings,
        )
    except ApprovalError as exc:
        sentence = str(exc)
        raise OutsideRefused(STATUSES.get(sentence, 400), sentence) from None


def detail_of(approval: Approval, body: Any) -> str:
    """The audit event's detail of a decision made: what was decided and by whom (`body` has
    passed `parse`)."""
    _approve, _given, approver = parse(body)
    decided = "Declined" if approval.status == "rejected" else "Approved"
    return f"{decided} by {approver}"


def view(approval: Approval) -> dict[str, Any]:
    return {
        "id": approval.id,
        "status": approval.status,
        "decided_via": views.untrusted(approval.decided_via),  # the app named the person
    }


def run_later(app: Any, approval: dict[str, Any]) -> None:
    """Run an approved card's actions in the background (`run_approved`), once its decision is
    committed."""
    if approval["status"] not in RUNNABLE:
        return
    task = asyncio.create_task(run_approved(app, approval["id"]))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def decide_approval_view(ctx: Ctx, approval_id: str, body: Any) -> dict[str, Any]:
    decided = await decide(ctx.db, ctx.request.app.state.settings, ctx.token, approval_id, body)
    setattr(ctx.request.state, STATE_PROJECT, decided.agent_id)
    setattr(ctx.request.state, STATE_DETAIL, detail_of(decided, body))
    return view(decided)


DECIDE_APPROVAL_BODY = {
    "approve": "true or false: approve or decline",
    "fingerprint": "text, up to 200 characters: the approval's fingerprint, from the task's view",
    "approver": "text, 1 to 120 characters: the person who decided in your app",
}


@call("POST", "/v1/approvals/{approval_id}/decision", DECIDE, "approve", body=DECIDE_APPROVAL_BODY)
async def decide_approval(ctx: Ctx, approval_id: str) -> JSONResponse:
    """Approve or decline an approval of a task this token started."""
    body = await json_body(ctx.request, BAD_DECISION)
    answer = await decide_approval_view(ctx, approval_id, body)
    runs = answer["status"] in RUNNABLE
    later = BackgroundTask(run_approved, ctx.request.app, answer["id"]) if runs else None
    # The call's writes commit before the answer is sent; the card runs after it is sent.
    return JSONResponse(jsonable_encoder(answer), headers=_headers(), background=later)
