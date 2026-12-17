"""The chain rules of hand-offs: how deep, who is already in the chain, how many, and the one
budget a whole task shares."""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.models import AssistantJob
from zerolag.handoffs.models import Handoff

MAX_DEPTH = 3
MAX_PER_ROOT = 10
MAX_SEND_BACKS = 2
MAX_CAN_ASK = 8
MIN_START_USD = Decimal("0.05")
# Kept back from hand-offs so the task's own job can finish with what comes back: the larger
# of MIN_START_USD and this share of the root's `max_usd`.
RESERVE_SHARE = Decimal("0.10")

TOO_DEEP = (
    "That would be a fourth hand-off in a row. Do this part yourself or answer with what you have."
)
IN_CHAIN = "{name} is already working on this task higher up, so it can't be asked again here."
TOO_MANY = "This task has already handed off 10 times. Finish with what you have."
NO_BUDGET = "This task's budget is used up, so nothing more can be handed off."
NOT_READY = "{name} isn't ready: it's paused, turned off or not deployed."
NOT_ALLOWED = "{name} isn't on your Can ask list."
SEND_BACKS_USED = (
    "{name}'s answer was already sent back twice; use the last answer or say what's wrong."
)
MEMBER_FAILED = "{name} couldn't finish: {reason}"


@dataclass(frozen=True)
class Position:
    """Where a job stands in a chain of hand-offs."""

    root_job_id: str
    depth: int
    chain: tuple[str, ...]
    outside: bool


async def position_of(db: AsyncSession, job: AssistantJob) -> Position:
    """From the job's hand-off row; a job with none is its own root (depth 0)."""
    row = await db.get(Handoff, job.handoff_id) if job.handoff_id else None
    if row is None:
        return Position(job.id, 0, (job.agent_id,), job.outside)
    return Position(row.root_job_id, row.depth, tuple(str(a) for a in row.chain), row.outside)


async def budget_left(db: AsyncSession, root_job_id: str) -> Decimal:
    """The root's `max_usd` less what the root job and every hand-off job under it spent, and
    less the cost of agent hand-offs (which have no job of their own)."""
    max_usd = await db.scalar(select(AssistantJob.max_usd).where(AssistantJob.id == root_job_id))
    root_handoffs = select(Handoff.id).where(Handoff.root_job_id == root_job_id)
    jobs = await db.scalar(
        select(func.coalesce(func.sum(AssistantJob.spent_usd), 0)).where(
            (AssistantJob.id == root_job_id) | AssistantJob.handoff_id.in_(root_handoffs)
        )
    )
    agents = await db.scalar(
        select(func.coalesce(func.sum(Handoff.cost_usd), 0)).where(
            Handoff.root_job_id == root_job_id, Handoff.callee_kind == "agent"
        )
    )
    return Decimal(max_usd or 0) - Decimal(jobs or 0) - Decimal(agents or 0)


async def handoff_budget(db: AsyncSession, root_job_id: str) -> Decimal:
    """What a new hand-off may spend: what the task has left less the root's reserve
    (`max(MIN_START_USD, RESERVE_SHARE × max_usd)`), so the root can still finish."""
    max_usd = await db.scalar(select(AssistantJob.max_usd).where(AssistantJob.id == root_job_id))
    reserve = max(MIN_START_USD, Decimal(max_usd or 0) * RESERVE_SHARE)
    return await budget_left(db, root_job_id) - reserve


async def refusal(
    db: AsyncSession, pos: Position, callee_project_id: str, callee_name: str
) -> str | None:
    """The first rule a hand-off would break, as a sentence; None if it may go ahead."""
    if pos.depth + 1 > MAX_DEPTH:
        return TOO_DEEP
    if callee_project_id in pos.chain:
        return IN_CHAIN.format(name=callee_name)
    count = await db.scalar(
        select(func.count()).select_from(Handoff).where(Handoff.root_job_id == pos.root_job_id)
    )
    if (count or 0) >= MAX_PER_ROOT:
        return TOO_MANY
    if await handoff_budget(db, pos.root_job_id) < MIN_START_USD:
        return NO_BUDGET
    return None
