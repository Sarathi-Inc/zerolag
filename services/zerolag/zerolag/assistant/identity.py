"""The Assistant's identity: one built-in agent row per owner (`projects.kind = 'assistant'`).

Created lazily and hidden from every owner-scoped read (`Project.owner_visible`). Approvals,
standing permissions, audit rows, tool events and usage all carry its id, like any agent's.
Its app permissions are all of the owner's connected apps (re-synced at each job start); it
has no standing permissions until the owner grants one on an approval card. A colleague's
connection shared with the owner (Level 10, plan 4) gets no permission row: whether Delegate
may use it is worked out at each call from the share (`may_use_shared`), within its level.

Its tokens are `assistant`-purpose tokens (gated like an agent's, counted toward the
owner's daily cap only) issued per job for in-process calls only: the plaintext lives
in this process's memory, never in a response, a log or the database.
"""

from dataclasses import dataclass, field

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.connections.models import AgentAppPermission, Connection
from zerolag.ids import new_id

KIND = "assistant"
TITLE = "Assistant"
# What people see it called in the Studio (its row keeps TITLE).
SHOWN_NAME = "Delegate"


@dataclass(frozen=True)
class AgentIdentity:
    owner_id: str
    agent_id: str
    # A job's in-process token (empty until the runtime issues one). Never shown.
    token: str = field(default="", repr=False, compare=False)

    def with_token(self, plaintext: str) -> "AgentIdentity":
        return AgentIdentity(self.owner_id, self.agent_id, plaintext)


async def assistant_project_id(db: AsyncSession, owner_id: str) -> str | None:
    """The owner's Assistant agent id, or None until the Assistant first runs."""
    return await db.scalar(
        select(Project.id).where(Project.owner_id == owner_id, Project.kind == KIND)
    )


async def may_use_shared(db: AsyncSession, owner_id: str, agent_id: str | None) -> bool:
    """Whether this agent may use connections colleagues share with its owner without an app
    permission row: only the owner's own Delegate. The share itself (and its level) is checked
    at the call (`connections.tools`)."""
    if agent_id is None:
        return False
    return await assistant_project_id(db, owner_id) == agent_id


async def ensure_identity(db: AsyncSession, owner_id: str) -> AgentIdentity:
    """The owner's Assistant agent, created on first use (race-safe: one per owner), with
    its app permissions brought in line with the owner's connections. The caller commits."""
    await db.execute(
        insert(Project)
        .values(
            id=new_id("prj"),
            owner_id=owner_id,
            kind=KIND,
            title=TITLE,
            prompt="",
            status="conversing",
            messages=[],
            transcript=[],
        )
        # A literal predicate: a bound one stops matching the partial index once Postgres
        # turns the prepared statement generic (after five runs on one connection).
        .on_conflict_do_nothing(
            index_elements=[Project.owner_id], index_where=text(f"kind = '{KIND}'")
        )
    )
    agent_id = await db.scalar(
        select(Project.id).where(Project.owner_id == owner_id, Project.kind == KIND)
    )
    assert agent_id is not None
    await _sync_app_permissions(db, owner_id, agent_id)
    return AgentIdentity(owner_id, agent_id)


async def _sync_app_permissions(db: AsyncSession, owner_id: str, agent_id: str) -> None:
    """Every app the owner has connected, with every action (risky ones still ask)."""
    apps = set(
        (await db.scalars(select(Connection.app).where(Connection.owner_id == owner_id))).all()
    )
    have = set(
        (
            await db.scalars(
                select(AgentAppPermission.app).where(AgentAppPermission.agent_id == agent_id)
            )
        ).all()
    )
    if gone := have - apps:
        await db.execute(
            delete(AgentAppPermission).where(
                AgentAppPermission.agent_id == agent_id, AgentAppPermission.app.in_(gone)
            )
        )
    if new := apps - have:
        await db.execute(
            insert(AgentAppPermission)
            .values([{"agent_id": agent_id, "app": a, "actions": None} for a in sorted(new)])
            .on_conflict_do_nothing()
        )
