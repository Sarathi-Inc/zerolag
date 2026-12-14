"""Clean-up (Level 8): old candidates and rules nobody needs.

`clean_candidates` (once a day, from the watcher): a candidate build that never went live
loses its stored files and its image `CANDIDATE_DAYS` after it was made. A build that any
version points at, that is deployed or previewed, or whose proposal is still running or
waiting for the owner is never touched; the build row itself stays (proposals name it). Only
Zerolag's own agent image tags of that build are removed (`images.image_tag`). A Docker error
is logged, and the build is tried again the next day (its files are kept until its image is
gone).

`stale_item`: a learned rule whose exact text has been in every version of the last
`RULE_DAYS` days (it was already in the version live `RULE_DAYS` ago) and that no approved
improvement wrote since, and whose removal the owner didn't discard in that time (discarding a
removal keeps the rule and starts its 90 days again). The loop proposes removing it (trigger
`tidy`, at most once per `TIDY_EVERY`): one `remove` operation, no improver call, measured and
gated as usual. Such a proposal always waits for the owner (`TIDY_SENTENCE`)."""

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import rule_items, split_rules
from zerolag.improve.models import Improvement
from zerolag.runtime import images
from zerolag.runtime.models import AgentRuntime
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

log = logging.getLogger(__name__)

CANDIDATE_DAYS = 7
RULE_DAYS = 90
TIDY_EVERY = timedelta(days=30)
TIDY_SENTENCE = "Remove a rule no change has needed for 90 days."


# --- old candidates -----------------------------------------------------------------------------


def _kept(build_id: Any) -> Any:
    """SQL: the build is a version's, deployed, or its proposal is running or in review."""
    versions = select(AgentVersion.build_id).where(AgentVersion.build_id.is_not(None))
    deployed = select(AgentRuntime.deployed_build_id).where(
        AgentRuntime.deployed_build_id.is_not(None)
    )
    waiting = select(Improvement.candidate_build_id).where(
        Improvement.candidate_build_id.is_not(None),
        Improvement.status.in_(("running", "review")),
    )
    return build_id.in_(versions) | build_id.in_(deployed) | build_id.in_(waiting)


def _previewed(app: Any) -> set[str]:
    return {
        str(s.build_id)
        for s in (getattr(app.state, "previews", None) or {}).values()
        if getattr(s, "build_id", None)
    }


async def clean_candidates(app: Any, now: datetime) -> int:
    """Remove the files and image of old candidates that never went live (see the module);
    returns how many builds were cleaned."""
    cutoff = now - timedelta(days=CANDIDATE_DAYS)
    async with app.state.sessionmaker() as db:
        rows = (
            await db.execute(
                select(Build.id, Build.project_id, AgentRuntime.slug)
                .outerjoin(AgentRuntime, AgentRuntime.project_id == Build.project_id)
                .where(
                    Build.candidate.is_(True),
                    Build.created_at < cutoff,
                    exists().where(BuildFile.build_id == Build.id),
                    ~_kept(Build.id),
                )
                .order_by(Build.created_at)
            )
        ).all()
        await db.commit()
    cleaned = 0
    for build_id, project_id, slug in rows:
        if build_id in _previewed(app):
            continue
        try:
            if await _clean(app, build_id, project_id, slug, cutoff):
                cleaned += 1
        except Exception:
            log.warning("candidate %s couldn't be cleaned; trying again tomorrow", build_id,
                        exc_info=True)  # fmt: skip
    return cleaned


async def _clean(app: Any, build_id: str, project_id: str, slug: str | None, cutoff: Any) -> bool:
    async with app.state.sessionmaker() as db:
        # under the agent's lock: a release or deploy of this build can't slip in meanwhile
        await db.get(Project, project_id, with_for_update=True)
        build = await db.get(Build, build_id, populate_existing=True)
        if (
            build is None
            or not build.candidate
            or build.created_at >= cutoff
            or await db.scalar(select(_kept(literal(build_id))))
            or build_id in _previewed(app)
        ):
            await db.commit()
            return False
        tags = {images.image_tag(project_id, build_id)}  # a preview before it had a slug
        if slug:
            tags.add(images.image_tag(slug, build_id))
        for tag in sorted(tags):
            await app.state.target.remove_image(tag)
            app.state.agent_images.discard(tag)
        await db.execute(delete(BuildFile).where(BuildFile.build_id == build_id))
        await db.commit()
    log.info("removed the files and image of old candidate %s", build_id)
    return True


# --- rules nobody needs -------------------------------------------------------------------------


async def _items(db: AsyncSession, version: AgentVersion) -> list[str]:
    """The version's learned rule items (an AI employee's are on the version)."""
    if version.build_id is None:
        return rule_items(version.rules or "")
    prompt = await db.scalar(
        select(BuildFile.content).where(
            BuildFile.build_id == version.build_id, BuildFile.path == "prompt.md"
        )
    )
    return rule_items(split_rules(prompt or "")[1])


async def stale_item(db: AsyncSession, project_id: str, now: datetime) -> str | None:
    """The first current rule item nobody needed for `RULE_DAYS` days (see the module), or
    None."""
    cutoff = now - timedelta(days=RULE_DAYS)
    current = await versions_store.current_version(db, project_id)
    if current is None:
        return None
    versions = list(
        await db.scalars(
            select(AgentVersion)
            .where(AgentVersion.project_id == project_id)
            .order_by(AgentVersion.created_at, AgentVersion.number)
        )
    )
    before = [v for v in versions if v.created_at <= cutoff]
    if not before:
        return None
    window = [before[-1], *(v for v in versions if v.created_at > cutoff), current]
    candidates = await _items(db, current)
    for v in window:
        if not candidates:
            return None
        have = set(await _items(db, v))
        candidates = [t for t in candidates if t in have]
    # Rarely reachable (the item was in every version since the cutoff), kept as the spec's rule.
    written: set[str] = set()
    for row in await db.scalars(
        select(Improvement).where(
            Improvement.project_id == project_id,
            Improvement.status == "approved",
            Improvement.approved_at > cutoff,
        )
    ):
        old = set(rule_items(row.old_rules or ""))
        written |= {t for t in rule_items(row.new_rules or "") if t not in old}
    # A removal the owner discarded means they kept the rule: its 90 days start again then.
    kept: set[str] = set()
    for row in await db.scalars(
        select(Improvement).where(
            Improvement.project_id == project_id,
            Improvement.trigger == "tidy",
            Improvement.status == "discarded",
            Improvement.finished_at > cutoff,
        )
    ):
        new = set(rule_items(row.new_rules or ""))
        kept |= {t for t in rule_items(row.old_rules or "") if t not in new}
    return next((t for t in candidates if t not in written and t not in kept), None)


def remove_op(rules: str, item: str) -> list[dict[str, Any]] | None:
    """The one `remove` operation that drops `item` from `rules`, or None when it is gone."""
    items = rule_items(rules)
    if item not in items:
        return None
    return [{"op": "remove", "item": items.index(item) + 1}]
