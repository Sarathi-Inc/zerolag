"""The one place access is decided: may this person do this to that thing?

Being in the same organisation grants nothing by itself: a colleague reaches a colleague's
thing only through a share (plan 2 adds shares here). Until then a person reaches what they
own, and an agent's collaborators (a `ProjectCollaborator` row, in any organisation) may use
and edit it, never manage it."""

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.sharing.models import ProjectCollaborator

# `manage` covers delete, sharing and owner-only settings.
Action = Literal["use", "edit", "manage"]


async def can(
    db: AsyncSession, user: User, action: Action, kind: str, owner_id: str, thing_id: str
) -> bool:
    if owner_id == user.id:
        return True
    if kind == "agent" and action in ("use", "edit"):
        row = await db.scalar(
            select(ProjectCollaborator.user_id).where(
                ProjectCollaborator.project_id == thing_id,
                ProjectCollaborator.user_id == user.id,
            )
        )
        return row is not None
    return False
