"""Notices: what the owner should hear about (a rollback, a pause, a watch's report), shown in
Zerolag and, for the kinds that need it, emailed. A notice's title and body are Zerolag's own
plain sentences: the agent's name, version numbers and counts, never run, feedback or case
text."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy.models import Notice


def email_ready(settings: Any) -> bool:
    return bool(getattr(settings, "smtp_host", None) and getattr(settings, "smtp_from", None))


async def add(
    db: AsyncSession,
    owner_id: str,
    project_id: str | None,
    kind: str,
    title: str,
    body: str,
    email: bool,
    *,
    settings: Any = None,
) -> Notice:
    """One notice for the owner; `email` asks for it to be emailed too (pending only when
    `settings`, the app's, can send mail; without them it stays in Zerolag). The caller
    commits."""
    notice = Notice(
        owner_id=owner_id,
        project_id=project_id,
        kind=kind,
        title=title[:300],
        body=body,
        email_status="pending"
        if email and settings is not None and email_ready(settings)
        else "none",
    )
    db.add(notice)
    await db.flush()
    return notice
