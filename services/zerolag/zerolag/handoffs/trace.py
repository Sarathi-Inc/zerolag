"""The trace of a task's hand-offs, and the chain an approval card shows.

`trace` resolves any job of a chain to its root and lists every hand-off under it in the order
they were made: who asked whom, how deep, its status, cost, a short preview of the request, and
whether its job waited on an approval. Owner only: another owner's job is simply not found.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantStep
from zerolag.connections.models import Approval
from zerolag.handoffs import members
from zerolag.handoffs.models import Handoff

PREVIEW = 200
NOT_FOUND = "That task wasn't found."


def _usd(value: Decimal | None) -> str:
    return f"{Decimal(value or 0):.6f}"


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


class _Names:
    """Agent names as people see them, looked up once each."""

    def __init__(self, db: AsyncSession, owner_id: str) -> None:
        self.db, self.owner_id, self.known = db, owner_id, {}

    async def __call__(self, agent_id: str) -> str:
        if agent_id not in self.known:
            self.known[agent_id] = await members.name_of(self.db, self.owner_id, agent_id)
        return self.known[agent_id]


async def chain_names(
    db: AsyncSession, owner_id: str, handoff_ids: list[str]
) -> dict[str, list[str]]:
    """Each hand-off's chain as names, from the root to the callee (the agent that asked)."""
    ids = [h for h in set(handoff_ids) if h]
    if not ids:
        return {}
    rows = await db.execute(
        select(Handoff.id, Handoff.chain).where(Handoff.id.in_(ids), Handoff.owner_id == owner_id)
    )
    name = _Names(db, owner_id)
    return {hid: [await name(str(a)) for a in chain or []] for hid, chain in rows.all()}


async def root_of(db: AsyncSession, owner_id: str, job_id: str) -> AssistantJob | None:
    """The root job of the chain `job_id` is in (itself when it isn't a hand-off's job)."""
    job = await db.scalar(
        select(AssistantJob).where(AssistantJob.id == job_id, AssistantJob.owner_id == owner_id)
    )
    if job is None or job.handoff_id is None:
        return job
    root_id = await db.scalar(select(Handoff.root_job_id).where(Handoff.id == job.handoff_id))
    if root_id is None:
        return job
    return await db.scalar(
        select(AssistantJob).where(AssistantJob.id == root_id, AssistantJob.owner_id == owner_id)
    )


async def trace(
    db: AsyncSession, owner_id: str, root_job_id: str, *, settings: Any = None
) -> dict | None:
    """The chain's root and its hand-offs in creation order; None when the owner has no such
    job. Any job of the chain may be passed. `settings` opens the sealed requests (default:
    the running app's)."""
    root = await root_of(db, owner_id, root_job_id)
    if root is None:
        return None
    if settings is None:
        app = jobs.current_app()
        settings = app.state.settings if app is not None else None
    name = _Names(db, owner_id)
    rows = list(
        (
            await db.scalars(
                select(Handoff)
                .where(Handoff.root_job_id == root.id, Handoff.owner_id == owner_id)
                .order_by(Handoff.created_at, Handoff.id)
            )
        ).all()
    )
    job_ids = [r.job_id for r in rows if r.job_id]
    spent: dict[str, Decimal] = {}
    if job_ids:
        found = await db.execute(
            select(AssistantJob.id, AssistantJob.spent_usd).where(AssistantJob.id.in_(job_ids))
        )
        spent = {jid: Decimal(s or 0) for jid, s in found.all()}
    by_job = {r.job_id: r.id for r in rows if r.job_id}
    out = []
    for row in rows:
        out.append(
            {
                "id": row.id,
                "parent_handoff_id": by_job.get(row.caller_job_id),
                "depth": row.depth,
                "from": await name(row.caller_agent_id),
                "to": await name(row.callee_project_id),
                "kind": row.callee_kind,
                "status": row.status,
                "request_preview": _preview(row, settings),
                "cost_usd": _usd(_cost(row, spent)),
                "send_back_of": row.send_back_of,
                "created_at": _iso(row.created_at),
                "ended_at": _iso(row.ended_at),
                "waited_on_approval": await _waited_on_approval(db, row),
            }
        )
    return {
        "root": {
            "job_id": root.id,
            "agent": await name(root.agent_id),
            "status": root.status,
            "spent_usd": _usd(root.spent_usd),
        },
        "handoffs": out,
    }


def _cost(row: Handoff, spent: dict[str, Decimal]) -> Decimal:
    """An ended hand-off's stored cost; a running employee hand-off's spend so far."""
    if row.callee_kind == "employee" and row.ended_at is None and row.job_id in spent:
        return spent[row.job_id]
    return Decimal(row.cost_usd or 0)


def _preview(row: Handoff, settings: Any) -> str:
    try:
        given = jobs.unseal(row.input_json, settings) or {}
    except Exception:  # noqa: BLE001 - an unreadable input shows as empty
        return ""
    return str(given.get("request") or "")[:PREVIEW]


async def _waited_on_approval(db: AsyncSession, row: Handoff) -> bool:
    """Its job asked for an approval (a step that waited on one, or a card it made)."""
    if row.job_id is None:
        return False
    stepped = exists().where(
        AssistantStep.job_id == row.job_id, AssistantStep.approval_id.is_not(None)
    )
    carded = exists().where(Approval.handoff_id == row.id)
    return bool(await db.scalar(select(or_(stepped, carded))))
