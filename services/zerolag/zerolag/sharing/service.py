"""Invite links and collaborators: creating, judging and accepting links."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.accounts.service import hash_token
from zerolag.builder.models import Project
from zerolag.config import Settings
from zerolag.sharing.access import is_employee_project
from zerolag.sharing.models import ProjectCollaborator, ProjectInviteLink

MAX_COLLABORATORS = 10
LINK_DAYS = 7

MESSAGES = {
    "expired": "This invite link has expired.",
    "used": "This invite link has already been used.",
    "cancelled": "This invite link was cancelled.",
    "own": "This is your own agent.",
    "employee": "AI employees can't be shared yet.",
    "full": "This agent already has 10 collaborators.",
}


def link_url(settings: Settings, token: str) -> str:
    return f"{settings.studio_base_url.rstrip('/')}/invite/{token}"


async def collaborator_count(db: AsyncSession, project_id: str) -> int:
    return (
        await db.scalar(
            select(func.count())
            .select_from(ProjectCollaborator)
            .where(ProjectCollaborator.project_id == project_id)
        )
    ) or 0


async def create_link(
    db: AsyncSession, project_id: str, user_id: str
) -> tuple[ProjectInviteLink, str]:
    token = secrets.token_urlsafe(32)
    link = ProjectInviteLink(
        project_id=project_id,
        token_hash=hash_token(token),
        created_by=user_id,
        expires_at=datetime.now(UTC) + timedelta(days=LINK_DAYS),
    )
    db.add(link)
    await db.flush()
    return link, token


@dataclass
class Judged:
    state: str
    link: ProjectInviteLink
    project: Project
    already: bool


async def find_link(db: AsyncSession, token: str, lock: bool = False) -> ProjectInviteLink | None:
    q = select(ProjectInviteLink).where(ProjectInviteLink.token_hash == hash_token(token))
    if lock:
        q = q.with_for_update()
    return await db.scalar(q)


async def judge(
    db: AsyncSession, link: ProjectInviteLink, user: User, lock: bool = False
) -> Judged | None:
    """The state of a link for one signed-in person; None when its agent is gone.

    `lock` locks the agent's row first, so accepts for one agent run one at a time and the
    collaborator cap and the already-a-collaborator check can't be raced.
    """
    q = select(Project).where(Project.id == link.project_id, Project.kind == "agent")
    if lock:
        q = q.with_for_update()
    project = await db.scalar(q)
    if project is None:
        return None
    owner = await db.get(User, project.owner_id)
    if owner is None or owner.disabled_at is not None:
        return None
    already = (await db.get(ProjectCollaborator, (project.id, user.id))) is not None
    if link.revoked_at is not None:
        state = "cancelled"
    elif project.owner_id == user.id:
        state = "own"
    elif already:
        state = "ok"
    elif link.used_at is not None:
        state = "used"
    elif link.expires_at <= datetime.now(UTC):
        state = "expired"
    elif await is_employee_project(db, project.id):
        state = "employee"
    elif await collaborator_count(db, project.id) >= MAX_COLLABORATORS:
        state = "full"
    else:
        state = "ok"
    return Judged(state, link, project, already)


async def accept(db: AsyncSession, link: ProjectInviteLink, user: User) -> Judged | None:
    """Judge a locked link and, when ok, add the collaborator and use the link up."""
    judged = await judge(db, link, user, lock=True)
    if judged is not None and judged.state == "ok" and not judged.already:
        db.add(
            ProjectCollaborator(
                project_id=judged.project.id, user_id=user.id, added_by=link.created_by
            )
        )
        link.used_by = user.id
        link.used_at = datetime.now(UTC)
        await db.flush()
    return judged
