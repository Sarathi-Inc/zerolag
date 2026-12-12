"""One name for an agent wherever people see it: an AI employee's chat-thread title (what its
workspace header shows), else the project's title."""

from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.assistant.models import AssistantThread
from zerolag.builder.models import Project
from zerolag.employees.models import Employee


def shown_name() -> Any:
    """The name column; use it on a select passed through `join_shown_name`."""
    return func.coalesce(func.nullif(AssistantThread.title, ""), Project.title)


def join_shown_name(stmt: Select) -> Select:
    """Adds the joins `shown_name()` reads, to a select that already has `Project`."""
    return stmt.outerjoin(Employee, Employee.project_id == Project.id).outerjoin(
        AssistantThread, AssistantThread.id == Employee.chat_thread_id
    )


async def employee_name(db: AsyncSession, employee: Employee) -> str:
    stmt = join_shown_name(select(shown_name()).select_from(Project)).where(
        Project.id == employee.project_id
    )
    return (await db.scalar(stmt)) or "AI employee"
