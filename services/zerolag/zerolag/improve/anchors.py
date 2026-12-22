"""Anchors: the owner's own ratings, used to check that the quality scorer agrees with them.

An owner's thumbs-up is a reply that should pass; a thumbs-down with a correction is one that
should fail. The release gate trusts quality scores only when the scorer agrees with enough of
these (`MIN_ANCHORS`, `MIN_AGREEMENT`). Callers' ratings are never anchors."""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.connections.crypto import ConnectionsError
from zerolag.feedback import store as feedback_store
from zerolag.feedback.models import TRUSTED, FeedbackItem
from zerolag.versions.score import score_reply

log = logging.getLogger(__name__)

MIN_ANCHORS = 3
MIN_AGREEMENT = 0.9
PASS_SCORE = 3  # a score at or above this reads as "pass"


@dataclass
class Anchor:
    item_id: str
    input: Any
    output: str
    expect_pass: bool


async def load_anchors(
    db: AsyncSession, settings: Any, project_id: str, limit: int = 20
) -> list[Anchor]:
    """Up to `limit` anchors from the owner's own ratings, newest first: a thumbs-up expects a
    pass, a thumbs-down with a correction a fail. Items with no stored output, from an erased
    user, or that can't be opened are skipped."""
    items = await db.scalars(
        select(FeedbackItem)
        .where(FeedbackItem.project_id == project_id, FeedbackItem.source.in_(TRUSTED))
        .order_by(FeedbackItem.created_at.desc(), FeedbackItem.id.desc())
    )
    out: list[Anchor] = []
    for item in items:
        if len(out) >= limit:
            break
        try:
            content = feedback_store.content_of(item, settings)
        except ConnectionsError:
            log.warning("skipped an anchor whose feedback can't be opened")
            continue
        output = content.get("output")
        if content.get("gone") or not isinstance(output, str) or not output.strip():
            continue
        if item.rating == "up":
            expect = True
        else:
            correction = content.get("correction")
            if not isinstance(correction, str) or not correction.strip():
                continue
            expect = False
        out.append(Anchor(item.id, content.get("input"), output, expect))
    return out


async def anchor_agreement(
    app: Any, owner_id: str, project_id: str, job: str, anchors: list[Anchor]
) -> tuple[int, int] | None:
    """(agreed, judged): how many anchors the scorer agrees with, out of those it scored (a
    score of `PASS_SCORE` or more is a pass; an unscored anchor isn't judged). None, with no
    model call, when there are fewer than `MIN_ANCHORS` (too few to judge the scorer). Raises
    `CapReached` when the daily cap refuses a call."""
    if len(anchors) < MIN_ANCHORS:
        return None
    agreed = judged = 0
    for a in anchors:
        score = await score_reply(app, owner_id, job, a.input, a.output, project_id=project_id)
        if score is None:
            continue
        judged += 1
        agreed += (score >= PASS_SCORE) == a.expect_pass
    return agreed, judged
