"""Notices: what the owner should hear about (a rollback, a pause, a watch's report), shown in
Zerolag and, for the kinds that need it, emailed. A notice's title and body are Zerolag's own
plain sentences: the agent's name, version numbers and counts, never run, feedback or case
text.

Emailed notices wait in an outbox (`email_status` `pending`) that the watcher tick drains:
`MAX_TRIES` tries, `RETRY_MINUTES` apart, then `failed`. A failure is logged by its class only.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.autonomy import mail
from zerolag.autonomy.models import Notice

log = logging.getLogger(__name__)

# Kinds that are emailed and shown in Home's "Needs you"; the rest are in-app, in the feed.
EMAILED = (
    "rolled_back",
    "rollback_failed",
    "shadow_failed",
    "canary_failed",
    "paused",
    "released",
    "needs_you",
    "builder_request",
    "judge_check",
)
IN_APP = ("watch_report", "rebuild_warning", "promoted", "drift")
DRAIN_BATCH = 20
MAX_TRIES = 3
# Wait after the 1st and 2nd failed tries; the 3rd failure marks the email failed.
RETRY_MINUTES = (5, 30)
OPEN_IN_ZEROLAG = "Open it in Zerolag: {url}"
# An email never quotes the improver's sentence (shown only in Zerolag): these kinds are
# emailed with their own fixed body.
EMAIL_BODIES = {
    "released": (
        "It learned a new rule. It passed every release check. Zerolag is watching it on real "
        "runs; undo it in Zerolag if you want."
    ),
}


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
        title=" ".join(title.split())[:300],  # one line: an email subject refuses CR/LF
        body=body,
        email_status="pending"
        if email and settings is not None and email_ready(settings)
        else "none",
    )
    db.add(notice)
    await db.flush()
    return notice


def _email_body(settings: Any, notice: Notice) -> str:
    base = str(getattr(settings, "studio_base_url", "") or "").rstrip("/")
    url = f"{base}/agents/{notice.project_id}" if notice.project_id else f"{base}/home"
    body = EMAIL_BODIES.get(notice.kind, notice.body)
    return f"{body}\n\n{OPEN_IN_ZEROLAG.format(url=url)}"


async def _try(app: Any, notice: Notice, to: str | None, now: datetime) -> None:
    """One try at one email; records the outcome on `notice` (the caller commits)."""
    settings = app.state.settings
    try:
        if not to:
            raise ValueError("no address")
        await mail.send(settings, to, notice.title, _email_body(settings, notice))
    except Exception as e:  # noqa: BLE001  (never escapes the tick; logged by class only)
        notice.email_attempts += 1
        if notice.email_attempts >= MAX_TRIES:
            notice.email_status, notice.next_email_at = "failed", None
            log.warning("a notice email failed for good (%s)", type(e).__name__)
        else:
            notice.next_email_at = now + timedelta(minutes=RETRY_MINUTES[notice.email_attempts - 1])
            log.warning("a notice email failed; trying again later (%s)", type(e).__name__)
        return
    notice.email_status, notice.next_email_at = "sent", None


async def drain(app: Any, now: datetime) -> None:
    """Send up to `DRAIN_BATCH` due emails (the watcher tick). Without SMTP set, pending
    emails wait (none are queued then anyway)."""
    if not email_ready(app.state.settings):
        return
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(Notice, User.email)
                .join(User, User.id == Notice.owner_id)
                .where(
                    Notice.email_status == "pending",
                    or_(Notice.next_email_at.is_(None), Notice.next_email_at <= now),
                )
                .order_by(Notice.created_at, Notice.id)
                .limit(DRAIN_BATCH)
                .with_for_update(of=Notice, skip_locked=True)
            )
        ).all()
        for notice, to in rows:
            await _try(app, notice, to, now)
        await db.commit()


async def mark_read(db: AsyncSession, owner_id: str, notice_id: str, now: datetime) -> bool:
    notice = await db.get(Notice, notice_id)
    if notice is None or notice.owner_id != owner_id:
        return False
    if notice.read_at is None:
        notice.read_at = now
    return True
