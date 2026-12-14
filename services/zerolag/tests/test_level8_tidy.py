"""Level 8 plan 3, Task 7: old candidates lose their files and image; a rule nobody needed for
90 days is proposed for removal, at most once a month, and always waits for the owner."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import docker.errors
import pytest
from sqlalchemy import func, select
from test_improve_api import FIXED
from test_improve_run import FakeRuns, _key, _setup  # noqa: F401  (fixture)

from zerolag.autonomy import loop, tidy
from zerolag.autonomy import store as autonomy_store
from zerolag.autonomy.models import AgentAutonomy, Notice
from zerolag.builder.models import Project
from zerolag.generate.models import Build, BuildFile
from zerolag.generate.rules import join_rules, split_rules
from zerolag.improve import improver
from zerolag.improve import run as improve_run
from zerolag.improve.models import Improvement
from zerolag.runtime import agents, images
from zerolag.runtime.target import LocalDocker
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentVersion

RULES = "- Keep replies short.\n- Mention the order number."


@pytest.fixture(autouse=True)
def _loop_on(monkeypatch):
    """The loop runs only with DBOS; tests drive it by hand. The weekly re-run stays out."""
    monkeypatch.setattr(loop, "in_use", lambda app: True)

    async def no_weekly(app, project_id, owner_id, now):
        return False

    monkeypatch.setattr(loop, "_weekly", no_weekly)


def _now() -> datetime:
    return datetime.now(UTC)


async def _agent(app, monkeypatch, tables=FIXED):
    fr = FakeRuns(*tables)
    c, oid, pid, v2, _fb, judge = await _setup(app, monkeypatch, fr)
    await c.aclose()
    return oid, pid, v2, judge


async def _build(app, pid, oid, *, candidate=True, age_days=8, files=True) -> str:
    async with app.state.sessionmaker() as s:
        b = Build(
            project_id=pid,
            owner_id=oid,
            prd_version=1,
            status="ready",
            candidate=candidate,
            created_at=_now() - timedelta(days=age_days),
        )
        s.add(b)
        await s.flush()
        if files:
            s.add_all(
                BuildFile(build_id=b.id, path=p, content=c)
                for p, c in {"prompt.md": "p", "Dockerfile": "FROM x"}.items()
            )
        await s.commit()
        return b.id


async def _files(app, build_id) -> int:
    async with app.state.sessionmaker() as s:
        return await s.scalar(
            select(func.count()).select_from(BuildFile).where(BuildFile.build_id == build_id)
        )


async def _slug(app, pid, slug) -> None:
    async with app.state.sessionmaker() as s:
        runtime = await agents.runtime_for(s, await s.get(Project, pid))
        runtime.slug = slug
        await s.commit()


async def test_old_candidate_files_and_image_removed(app, monkeypatch, fake_target):
    assert (tidy.CANDIDATE_DAYS, tidy.RULE_DAYS) == (7, 90)
    assert tidy.TIDY_EVERY == timedelta(days=30)
    oid, pid, v2, _judge = await _agent(app, monkeypatch)
    slug = f"refund-{pid[-6:]}"
    await _slug(app, pid, slug)
    old = await _build(app, pid, oid)
    young = await _build(app, pid, oid, age_days=6)
    waiting = await _build(app, pid, oid)  # its proposal waits for the owner
    previewed = await _build(app, pid, oid)
    async with app.state.sessionmaker() as s:
        s.add(
            Improvement(
                project_id=pid,
                owner_id=oid,
                base_version_id=v2.id,
                status="review",
                candidate_build_id=waiting,
            )
        )
        await s.commit()
    app.state.previews[pid] = SimpleNamespace(build_id=previewed)
    tags = {b: images.image_tag(slug, b) for b in (old, young, waiting, previewed)}
    by_id = images.image_tag(pid, old)  # a preview before the agent had a slug
    for tag in [*tags.values(), by_id, "postgres:16", "zerolag-agent/other:bld_x"]:
        fake_target.images[tag] = {"Dockerfile": "FROM x"}
    app.state.agent_images.update([tags[old], by_id])

    # Docker fails: nothing is deleted, and the next day tries again
    async def broken(tag):
        raise docker.errors.APIError("in use")

    real = fake_target.remove_image
    monkeypatch.setattr(fake_target, "remove_image", broken)
    assert await tidy.clean_candidates(app, _now()) == 0
    assert await _files(app, old) == 2 and tags[old] in fake_target.images
    monkeypatch.setattr(fake_target, "remove_image", real)

    assert await tidy.clean_candidates(app, _now()) == 1
    assert await _files(app, old) == 0
    assert tags[old] not in fake_target.images and by_id not in fake_target.images
    assert tags[old] not in app.state.agent_images and by_id not in app.state.agent_images
    for kept in (young, waiting, previewed):
        assert await _files(app, kept) == 2
        assert tags[kept] in fake_target.images
    assert {"postgres:16", "zerolag-agent/other:bld_x"} <= set(fake_target.images)
    async with app.state.sessionmaker() as s:
        assert await s.get(Build, old) is not None  # the row stays: proposals name it
    assert await tidy.clean_candidates(app, _now()) == 0  # done once
    app.state.previews.pop(pid, None)


async def test_version_builds_and_images_kept(app, monkeypatch, fake_target):
    oid, pid, _v2, _judge = await _agent(app, monkeypatch)
    async with app.state.sessionmaker() as s:
        versions = list(await s.scalars(select(AgentVersion).where(AgentVersion.project_id == pid)))
        version_builds = [v.build_id for v in versions]
        for bid in version_builds:  # even marked candidate, a version's build is kept
            b = await s.get(Build, bid)
            b.candidate, b.created_at = True, _now() - timedelta(days=30)
        await s.commit()
    deployed = await _build(app, pid, oid, age_days=30)
    async with app.state.sessionmaker() as s:
        runtime = await agents.runtime_for(s, await s.get(Project, pid))
        runtime.deployed_build_id = deployed
        await s.commit()
    tags = [images.image_tag(pid, b) for b in [*version_builds, deployed]]
    for tag in tags:
        fake_target.images[tag] = {"Dockerfile": "FROM x"}
    assert await tidy.clean_candidates(app, _now()) == 0
    for bid in [*version_builds, deployed]:
        assert await _files(app, bid) > 0
    assert set(tags) <= set(fake_target.images)


async def test_local_docker_removes_only_zerolag_agent_images():
    removed: list[str] = []

    class Image:
        def __init__(self, labels):
            self.labels = labels

    class Images:
        def get(self, tag):
            if tag.endswith(":gone"):
                raise docker.errors.ImageNotFound("gone")
            return Image({} if tag.endswith(":theirs") else {"zerolag.managed": "true"})

        def remove(self, image, **kw):
            removed.append(image)

    target = LocalDocker("zerolag_agents", client_factory=lambda: SimpleNamespace(images=Images()))
    await target.remove_image("zerolag-agent/refund:bld_1")
    await target.remove_image("zerolag-agent/refund:gone")  # missing is fine
    await target.remove_image("zerolag-agent/refund:theirs")  # not labelled ours: kept
    for other in ("postgres:16", "zerolag-agent/../x:y", "redis", "zerolag-agent/a"):
        with pytest.raises(ValueError):
            await target.remove_image(other)
    assert removed == ["zerolag-agent/refund:bld_1"]


async def _with_rules(app, pid, rules: str, ages: list[int]) -> None:
    """Every version's build carries `rules`; the versions were made `ages` days ago."""
    async with app.state.sessionmaker() as s:
        versions = list(
            await s.scalars(
                select(AgentVersion)
                .where(AgentVersion.project_id == pid)
                .order_by(AgentVersion.number)
            )
        )
        for v, age in zip(versions, ages, strict=True):
            f = await s.scalar(
                select(BuildFile).where(
                    BuildFile.build_id == v.build_id, BuildFile.path == "prompt.md"
                )
            )
            f.content = join_rules(split_rules(f.content)[0], rules)
            v.created_at = _now() - timedelta(days=age)
        await s.commit()


async def _improvements(app, pid) -> list[Improvement]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Improvement)
                .where(Improvement.project_id == pid)
                .order_by(Improvement.created_at)
            )
        )


async def _idle() -> None:
    await asyncio.wait_for(improve_run.wait_idle(), 30)


async def test_stale_rule_proposed_once_a_month(app, monkeypatch):
    oid, pid, _v2, judge = await _agent(app, monkeypatch, tables=(FIXED[0], FIXED[0]))
    await _with_rules(app, pid, RULES, [100, 60])
    async with app.state.sessionmaker() as s:
        assert await tidy.stale_item(s, pid, _now()) == "Keep replies short."
        # an approved change that wrote the rule since keeps it
        s.add(
            Improvement(
                project_id=pid,
                owner_id=oid,
                base_version_id=_v2.id,
                status="approved",
                old_rules="- Mention the order number.",
                new_rules=RULES,
                approved_at=_now() - timedelta(days=20),
            )
        )
        await s.flush()
        assert await tidy.stale_item(s, pid, _now()) == "Mention the order number."
        await s.rollback()
    # a rule that first appeared less than 90 days ago is not stale
    await _with_rules(app, pid, RULES, [80, 60])
    async with app.state.sessionmaker() as s:
        assert await tidy.stale_item(s, pid, _now()) is None
    await _with_rules(app, pid, RULES, [100, 60])

    now = _now()
    assert await loop.consider(app, pid, now) == "tidy"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert (row.trigger, row.status) == ("tidy", "review")
    assert row.sentence == tidy.TIDY_SENTENCE == "Remove a rule no change has needed for 90 days."
    assert row.new_rules == "- Mention the order number."
    assert row.gate_passed is False and row.gate_rule == "gain"
    assert not any(c["system"] == improver.SYSTEM for c in judge.calls)  # no improver call
    async with app.state.sessionmaker() as s:
        assert (await s.get(AgentAutonomy, pid)).tidy_at == now
        (await s.get(Improvement, row.id)).status = "discarded"
        await s.commit()

    assert await loop.consider(app, pid, now + timedelta(days=1)) is None  # once a month
    assert len(await _improvements(app, pid)) == 1
    assert await loop.consider(app, pid, now + timedelta(days=31)) == "tidy"
    await _idle()
    assert [r.trigger for r in await _improvements(app, pid)] == ["tidy", "tidy"]


async def test_tidy_never_releases_by_itself(app, monkeypatch):
    # even a removal that would fix a test and pass the gate waits for the owner
    oid, pid, v2, _judge = await _agent(app, monkeypatch)
    await _with_rules(app, pid, RULES, [100, 95])
    async with app.state.sessionmaker() as s:
        auto = await autonomy_store.ensure_row(s, pid, oid)
        auto.standing = "automatic"
        await s.commit()
    assert await loop.consider(app, pid, _now()) == "tidy"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert (row.status, row.released_by) == ("review", None)
    assert row.ask_reason == tidy.TIDY_SENTENCE
    async with app.state.sessionmaker() as s:
        assert (await versions_store.current_version(s, pid)).number == v2.number
        needs = list(
            await s.scalars(
                select(Notice).where(Notice.project_id == pid, Notice.kind == "needs_you")
            )
        )
    assert [n.body for n in needs] == [tidy.TIDY_SENTENCE]


async def test_the_watcher_cleans_candidates_once_a_day(app, monkeypatch):
    from zerolag.autonomy import watcher

    calls: list[datetime] = []

    async def clean(app_, now):
        calls.append(now)
        return 0

    monkeypatch.setattr(tidy, "clean_candidates", clean)
    monkeypatch.setattr(watcher, "_tidied_on", None, raising=False)
    now = _now()
    await watcher.run_watch(app, now)
    await watcher.run_watch(app, now + timedelta(minutes=5))
    await watcher.run_watch(app, now + timedelta(days=1))
    assert calls == [now, now + timedelta(days=1)]


async def _discard(app, iid, at) -> None:
    """The owner's Discard, as the route stores it."""
    async with app.state.sessionmaker() as s:
        row = await s.get(Improvement, iid)
        row.status, row.finished_at = "discarded", at
        await s.commit()


async def test_a_rule_the_owner_kept_restarts_its_90_days(app, monkeypatch):
    _oid, pid, _v2, _judge = await _agent(app, monkeypatch, tables=(FIXED[0], FIXED[0]))
    await _with_rules(app, pid, RULES, [100, 60])
    now = _now()
    assert await loop.consider(app, pid, now) == "tidy"
    await _idle()
    (row,) = await _improvements(app, pid)
    assert row.new_rules == "- Mention the order number."  # removing "Keep replies short."
    await _discard(app, row.id, now)

    # the owner kept it: 30 days on, the agent doesn't ask about that rule again
    later = now + timedelta(days=31)
    async with app.state.sessionmaker() as s:
        assert await tidy.stale_item(s, pid, later) == "Mention the order number."
    assert await loop.consider(app, pid, later) == "tidy"
    await _idle()
    second = (await _improvements(app, pid))[-1]
    assert "Keep replies short." in second.new_rules
    # 90 days after the owner kept it, it may be asked about again
    await _discard(app, second.id, later)
    async with app.state.sessionmaker() as s:
        assert await tidy.stale_item(s, pid, later) is None
        assert await tidy.stale_item(s, pid, now + timedelta(days=91)) == "Keep replies short."


async def test_looking_for_an_unused_rule_happens_once_a_day(app, monkeypatch):
    # every version's rules are read for it: not on every five-minute tick
    _oid, pid, _v2, _judge = await _agent(app, monkeypatch, tables=(FIXED[0], FIXED[0]))
    scans: list = []
    real = tidy.stale_item

    async def counted(db, project_id, now):
        scans.append(now)
        return await real(db, project_id, now)

    monkeypatch.setattr(tidy, "stale_item", counted)
    now = _now()
    assert await loop.consider(app, pid, now) is None  # no rule is old enough
    assert await loop.consider(app, pid, now + timedelta(minutes=5)) is None
    assert len(scans) == 1
    assert await loop.consider(app, pid, now + timedelta(days=1)) is None
    assert len(scans) == 2
