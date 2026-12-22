"""One dependency for every agent route: who may act on this agent, and as whom.

A co-editor (an edit share, `role` "editor") and a collaborator (a `ProjectCollaborator` row:
someone outside the owner's organisation, from before co-editors) work on the owner's agent:
`scope` is the owner's for the agent's data, and `person` is who acts. Neither ever sees the
owner's other things, usage or real runs. Strangers, and people the agent is only shared with
for use (they use it as themselves through the employee routes), get 404. Owner-only routes
answer a co-editor 404, as if they weren't there, and a collaborator 403 (as before).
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
from zerolag.orgs.access import can, is_collaborator, share_level
from zerolag.scoped import OwnerScope

# "user": someone the agent is shared with for use, through their personal token's `/v1`
# calls that need only use (seeing the agent), and on the Try page of a shared chat or io
# agent (`usable_access`); never on the Studio's other agent routes.
Role = Literal["owner", "editor", "collaborator", "user"]
OWNER_ONLY = "Only the agent's owner can do that."


@dataclass(frozen=True)
class AgentAccess:
    scope: OwnerScope
    project: Project
    user: User
    role: Role
    owner: User
    # Who acts: the signed-in person (equal to `user`; left out, it is set to `user`).
    person: User | None = None
    # The person's personal token acting through `/v1` or `/mcp` (None in the Studio): its
    # work is recorded as "token", never as the person's own, and its spend counts toward the
    # token's cap.
    personal_token_id: str | None = None

    def __post_init__(self) -> None:
        if self.person is None:
            object.__setattr__(self, "person", self.user)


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
    role: Role
    if await share_level(db, user, "agent", project.owner_id, project.id) == "edit":
        role = "editor"  # a co-editor: an edit share to them by name, in the owner's organisation
    elif await is_collaborator(db, user, project.id):
        # An AI employee is shared with a collaborator in helper mode: its owner-only routes
        # (routines, pause, the owner's chat, outside access, approvals) stay keyed on the
        # owner's id.
        role = "collaborator"
    else:
        # Reached through a use share only (Level 10): they use it as themselves (their own
        # chat, apps and memory through the employee routes), never on its agent routes.
        raise HTTPException(status_code=404, detail="Not found")
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        raise HTTPException(status_code=404, detail="Not found")
    return AgentAccess(OwnerScope(db, owner.id), project, user, role, owner)


async def usable_access(
    project_id: str, db: Db, user: Annotated[User, Depends(current_user)]
) -> AgentAccess:
    """`agent_access`, and also someone the agent is shared with for use only (role "user",
    acting as themselves). For the few routes opened for use (a shared chat or io agent's
    Try page); everyone else still gets 404."""
    try:
        return await agent_access(project_id, db, user)
    except HTTPException as e:
        if e.status_code != 404:
            raise
    project = await db.scalar(
        select(Project).where(Project.id == project_id, Project.kind == "agent")
    )
    if project is None or not await can(db, user, "use", "agent", project.owner_id, project.id):
        raise HTTPException(status_code=404, detail="Not found")
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        raise HTTPException(status_code=404, detail="Not found")
    return AgentAccess(OwnerScope(db, owner.id), project, user, "user", owner)


async def owner_only_access(access: Annotated[AgentAccess, Depends(agent_access)]) -> AgentAccess:
    if access.role == "editor":  # owner-only things aren't there for a co-editor
        raise HTTPException(status_code=404, detail="Not found")
    if access.role != "owner":
        raise HTTPException(status_code=403, detail=OWNER_ONLY)
    return access


def not_owner(access: AgentAccess) -> bool:
    """A co-editor or a collaborator: they never see the owner's spending, limits, other
    knowledge, apps, skills or agents."""
    return access.role != "owner"


def actor_user_id_of(access: AgentAccess) -> str | None:
    """The collaborator who did it (their spend counts toward the agent's helper allowance),
    or None for the owner."""
    return access.user.id if access.role == "collaborator" else None


def payer_id_of(access: AgentAccess) -> str | None:
    """The co-editor who pays for what they start here (their builder turns, builds, saved
    test runs and preview sessions run on their own account and caps), or None: the owner's
    account pays (the owner's own work, and an outside collaborator's, on the helper
    allowance)."""
    assert access.person is not None
    return access.person.id if access.role == "editor" else None


TOKEN = "token"  # the actor of what a personal token did: never the owner's own
# People's actors Level 8 never trusts as the owner's. A co-editor ("editor") is trusted.
NOT_OWNER = ("collaborator", TOKEN)


def actor_id_of(access: AgentAccess) -> str | None:
    """The co-editor or collaborator who did it (named on its Changes line), or None."""
    return access.user.id if access.role in ("editor", "collaborator") else None


def actor_of(access: AgentAccess) -> str:
    """Who did it, as recorded on feedback, saved cases, Changes lines and improvements:
    "owner", "editor" (a co-editor), "collaborator", or "token" for the owner's personal
    token (an AI tool's action is never recorded as the owner's own)."""
    return TOKEN if access.personal_token_id is not None else access.role


Agent = Annotated[AgentAccess, Depends(agent_access)]
Usable = Annotated[AgentAccess, Depends(usable_access)]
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
