"""One dependency for every agent route: who may act on this agent, and as whom.

A collaborator acts as the owner for that one agent (`scope` is the owner's), so every
cost lands on the owner. Strangers, and people the agent is only shared with (a use share:
they use it as themselves through the employee routes), get 404; owner-only routes refuse
collaborators with 403.
"""

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.employees.models import Employee
from zerolag.orgs.access import can, is_collaborator
from zerolag.scoped import OwnerScope


@dataclass(frozen=True)
class AgentAccess:
    scope: OwnerScope
    project: Project
    user: User
    role: Literal["owner", "collaborator"]
    owner: User
    # The owner's personal token acting through `/v1` or `/mcp` (None in the Studio): its
    # work is recorded as "token", never as the owner's own, and its spend counts toward the
    # token's cap.
    personal_token_id: str | None = None


async def agent_access(
    project_id: str, db: Db, user: Annotated[User, Depends(current_user)]
) -> AgentAccess:
    project = await db.scalar(
        select(Project).where(Project.id == project_id, Project.kind == "agent")
    )
    # `can` decides; a colleague in the same organisation without a share is a stranger here.
    if project is None or not await can(db, user, "use", "agent", project.owner_id, project.id):
        raise HTTPException(status_code=404, detail="Not found")
    if project.owner_id == user.id:
        return AgentAccess(OwnerScope(db, user.id), project, user, "owner", user)
    if not await is_collaborator(db, user, project.id):
        # Reached through a share only (Level 10): they use it as themselves (their own chat,
        # apps and memory through the employee routes), never act as the owner on its agent
        # routes.
        raise HTTPException(status_code=404, detail="Not found")
    # A collaborator. An AI employee is shared in helper mode: its owner-only routes
    # (routines, pause, the owner's chat, outside access, approvals) stay keyed on the owner's id.
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        raise HTTPException(status_code=404, detail="Not found")
    return AgentAccess(OwnerScope(db, owner.id), project, user, "collaborator", owner)


async def owner_only_access(access: Annotated[AgentAccess, Depends(agent_access)]) -> AgentAccess:
    if access.role != "owner":
        raise HTTPException(status_code=403, detail="Only the agent's owner can do that.")
    return access


def actor_user_id_of(access: AgentAccess) -> str | None:
    """The collaborator who did it (their spend counts toward the agent's helper allowance),
    or None for the owner."""
    return access.user.id if access.role == "collaborator" else None


TOKEN = "token"  # the actor of what a personal token did: never the owner's own
NOT_OWNER = ("collaborator", TOKEN)  # people's actors Level 8 never trusts as the owner's


def actor_of(access: AgentAccess) -> str:
    """Who did it, as recorded on feedback, saved cases, Changes lines and improvements:
    "owner", "collaborator", or "token" for the owner's personal token (an AI tool's action
    is never recorded as the owner's own)."""
    return TOKEN if access.personal_token_id is not None else access.role


Agent = Annotated[AgentAccess, Depends(agent_access)]
OwnerAgent = Annotated[AgentAccess, Depends(owner_only_access)]


async def is_employee_project(db: AsyncSession, project_id: str) -> bool:
    return (
        await db.scalar(select(Employee.project_id).where(Employee.project_id == project_id))
    ) is not None


# Routes keyed by `{agent_id}` (the knowledge checklist): the same rules under that name.
async def agent_access_by_id(
    agent_id: str, db: Db, user: Annotated[User, Depends(current_user)]
) -> AgentAccess:
    return await agent_access(agent_id, db, user)


async def owner_only_access_by_id(
    access: Annotated[AgentAccess, Depends(agent_access_by_id)],
) -> AgentAccess:
    return await owner_only_access(access)


AgentById = Annotated[AgentAccess, Depends(agent_access_by_id)]
OwnerAgentById = Annotated[AgentAccess, Depends(owner_only_access_by_id)]


async def employee_helper(access: AgentAccess) -> bool:
    """A collaborator on an AI employee (helper mode): they see and act on only what their
    own test conversations made (feedback, saved tests), never the owner's conversations."""
    return access.role == "collaborator" and await is_employee_project(
        access.scope.db, access.project.id
    )


def helper_job_ids(access: AgentAccess, job_id: str | None = None) -> Any:
    """The ids of the jobs on this collaborator's own helper threads on this agent (a select,
    for `in_`), or only `job_id` among them."""
    from zerolag.assistant.models import AssistantJob, AssistantThread

    q = (
        select(AssistantJob.id)
        .join(AssistantThread, AssistantThread.id == AssistantJob.thread_id)
        .where(
            AssistantThread.agent_id == access.project.id,
            AssistantThread.owner_id == access.owner.id,
            AssistantThread.helper_user_id == access.user.id,
        )
    )
    return q if job_id is None else q.where(AssistantJob.id == job_id)
