"""Level 8 plan 2, Task 5: watch every release and roll back a rules change that makes things
worse."""

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_runtime_deploy import (
    _two_ready_versions,
    agents,  # noqa: F401  (fixture)
    deploy_now,
    login,
    ready_project,
    runtime,
    settle_all,
)
from test_runtime_preview import Upstream

from zerolag.autonomy import collect, history, store, watch
from zerolag.autonomy.models import AgentAutonomy, AgentRun, DeployEvent, Notice, ReleaseWatch
from zerolag.builder.models import Project
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.improve.anchors import load_anchors
from zerolag.improve.models import Improvement
from zerolag.versions import store as versions_store
from zerolag.versions.models import AgentChange, AgentVersion

S = collect.Stats


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


# --- the rules --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("new", "base", "expected"),
    [
        (S(runs=100, failed=16), S(runs=100, failed=5), "failed"),
        (S(runs=100, failed=14), S(runs=100, failed=5), None),
        (S(runs=20, thumbs_down=2), S(runs=20, thumbs_down=1), None),  # fewer than 3
        (S(runs=20, thumbs_down=3), S(runs=20, thumbs_down=1), "thumbs_down"),
        (S(runs=20, thumbs_down=3), S(runs=20, thumbs_down=0), "thumbs_down"),
        (S(runs=40, thumbs_down=3), S(runs=20, thumbs_down=1), None),  # 7.5% vs 5%: not doubled
        (S(runs=20, tool_errors=4), S(runs=20, tool_errors=2), "tool_errors"),
        (S(runs=20, refused=3), S(runs=20, refused=0), "refused"),
        (S(runs=20, mean_cost=1.51), S(runs=20, mean_cost=1.0), "cost"),
        (S(runs=20, mean_cost=1.49), S(runs=20, mean_cost=1.0), None),
        (S(runs=20, mean_cost=None), S(runs=20, mean_cost=1.0), None),
        (S(runs=20, mean_cost=9.0), S(runs=20, mean_cost=None), None),
        (S(runs=20, failed=20), S(runs=0), None),  # no baseline runs: nothing to compare
    ],
)
def test_verdict_rules(new, base, expected):
    assert watch.verdict(new, base) == expected


# --- helpers ----------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


async def _agent(
    app, kind: str = "improve", gate: bool | None = True, clients: list | None = None
) -> tuple[str, str, str, str]:
    """A built (not deployed) agent with v1 and v2 (`kind`), v2 approved from an improvement
    when `kind` is improve: (project id, owner id, v1 build, v2 build). The owner's signed-in
    client goes into `clients` when given."""
    c, owner = await login(app)
    if clients is not None:
        clients.append(c)
    else:
        await c.aclose()
    pid, first = await ready_project(app, owner)
    b1, b2 = await _two_ready_versions(app, owner, pid, first)
    async with app.state.sessionmaker() as s:
        v1, v2 = await _versions(s, pid)
        v2.kind = kind
        if kind == "improve":
            s.add(
                Improvement(
                    project_id=pid,
                    owner_id=owner,
                    status="approved",
                    base_version_id=v1.id,
                    version_number=2,
                    gate_passed=gate,
                )
            )
        await s.commit()
    return pid, owner, b1, b2


async def _versions(s, pid) -> list[AgentVersion]:
    return list(
        await s.scalars(
            select(AgentVersion).where(AgentVersion.project_id == pid).order_by(AgentVersion.number)
        )
    )


async def _event(app, pid, owner, number, at, actor="owner") -> None:
    async with app.state.sessionmaker() as s:
        e = await history.record_live(s, pid, owner, number, None, actor)
        e.at = at
        await s.commit()


async def _runs(app, pid, number, start, count, failed=0, cost=None, prefix=None) -> None:
    prefix = prefix or f"v{number}_{start.timestamp():.0f}"
    async with app.state.sessionmaker() as s:
        for i in range(count):
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=f"{prefix}_{i}",
                    version_number=number,
                    created_at=start + timedelta(minutes=i),
                    failed=i < failed,
                    cost_usd=cost,
                )
            )
        await s.commit()


async def _released(app, pid, owner, released_at, base_runs=20, base_failed=1) -> None:
    """v1 live 10 days before `released_at` with its runs, then v2 live at `released_at`."""
    await _event(app, pid, owner, 1, released_at - timedelta(days=10))
    await _runs(app, pid, 1, released_at - timedelta(days=3), base_runs, base_failed)
    await _event(app, pid, owner, 2, released_at)


async def _watches(app, pid) -> list[ReleaseWatch]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(ReleaseWatch)
                .where(ReleaseWatch.project_id == pid)
                .order_by(ReleaseWatch.started_at)
            )
        )


async def _notices(app, pid) -> list[Notice]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(Notice).where(Notice.project_id == pid).order_by(Notice.created_at)
            )
        )


async def _autonomy(app, pid) -> AgentAutonomy | None:
    async with app.state.sessionmaker() as s:
        return await s.get(AgentAutonomy, pid)


async def _current(app, pid) -> int:
    async with app.state.sessionmaker() as s:
        return (await versions_store.current_version(s, pid)).number


async def _rollback_items(app, pid) -> list[FeedbackItem]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(FeedbackItem).where(
                    FeedbackItem.project_id == pid, FeedbackItem.source == "rollback"
                )
            )
        )


# --- windows ----------------------------------------------------------------------------------


async def test_window_waits_for_24_hours_even_at_30_runs(app):
    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=2)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 30, failed=1)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.kind, w.stage, w.version_number, w.previous_number) == ("rules", "watching", 2, 1)
    assert w.improvement_id is not None and w.gate_passed is True
    await watch.advance(app, pid, released + timedelta(hours=23))
    assert (await _watches(app, pid))[0].stage == "watching"
    await watch.advance(app, pid, released + timedelta(hours=25))
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "clean")
    assert [n.kind for n in await _notices(app, pid)] == ["watch_report"]


async def test_window_with_19_runs_closes_not_enough_at_7_days(app):
    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=1)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 19, failed=19)  # all bad, too few
    await watch.advance(app, pid, _now())
    await watch.advance(app, pid, released + timedelta(days=6))
    (w,) = await _watches(app, pid)
    assert w.stage == "watching"  # never judged on fewer than 20
    assert await _current(app, pid) == 2
    await watch.advance(app, pid, released + timedelta(days=7, minutes=1))
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "not_enough")
    assert await _current(app, pid) == 2
    assert (await _autonomy(app, pid)).clean_releases == 1  # gate passed: it counts
    (n,) = await _notices(app, pid)
    assert n.kind == "watch_report" and "19" in n.body


async def test_clean_window_counts_a_clean_release_only_when_gate_passed(app):
    for gate, expected in ((True, 1), (False, 0), (None, 0)):
        pid, owner, _b1, _b2 = await _agent(app, gate=gate)
        released = _now() - timedelta(days=2)
        await _released(app, pid, owner, released)
        await _runs(app, pid, 2, released + timedelta(minutes=1), 30, failed=1)
        await watch.advance(app, pid, _now())
        (w,) = await _watches(app, pid)
        assert w.outcome == "clean"
        row = await _autonomy(app, pid)
        assert (row.clean_releases if row else 0) == expected
        assert (row.standing if row else "suggest") == "suggest"  # never promotes here


# --- rollback ---------------------------------------------------------------------------------


async def test_rules_release_that_gets_worse_rolls_back(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    b1, _b2 = await _two_ready_versions(app, owner, pid, first)
    async with app.state.sessionmaker() as s:
        v1, v2 = await _versions(s, pid)
        v2.kind = "improve"
        s.add(
            Improvement(
                project_id=pid,
                owner_id=owner,
                status="approved",
                base_version_id=v1.id,
                version_number=2,
                gate_passed=True,
            )
        )
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    await deploy_now(app, c, pid)  # v1
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = None
        await s.commit()
    await deploy_now(app, c, pid)  # v2, the rules release
    released = _now() - timedelta(hours=3)
    async with app.state.sessionmaker() as s:
        e1, e2 = list(
            await s.scalars(
                select(DeployEvent).where(DeployEvent.project_id == pid).order_by(DeployEvent.at)
            )
        )
        e1.at, e2.at = released - timedelta(days=10), released
        row = await store.ensure_row(s, pid, owner)
        row.standing, row.clean_releases = "automatic", 3
        await s.commit()
    await _runs(app, pid, 1, released - timedelta(days=3), 20, failed=1)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)
    async with app.state.sessionmaker() as s:  # a caller's thumbs-down on a good run
        s.add(
            FeedbackItem(
                project_id=pid,
                owner_id=owner,
                source="caller",
                agent_feedback_id="f1",
                run_id=f"v2_{(released + timedelta(minutes=1)).timestamp():.0f}_19",
                rating="down",
                content_ciphertext="x",
            )
        )
        await s.commit()

    await watch.advance(app, pid, _now())
    await settle_all(app)

    (w,) = await _watches(app, pid)
    assert (w.kind, w.stage, w.outcome) == ("rules", "closed", "rolled_back")
    assert await _current(app, pid) == 1
    assert (await runtime(app, pid)).deployed_build_id == b1
    async with app.state.sessionmaker() as s:
        last = await history.last_event(s, pid)
        assert (last.version_number, last.actor, last.rollback) == (1, "agent", True)
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid, AgentChange.kind == "revert")
            .order_by(AgentChange.created_at.desc())
        )
    assert change.actor == "agent"
    assert change.reason == "More runs failed on v2 than on v1."
    assert change.summary == "Rolled back to v1 by itself: More runs failed on v2 than on v1."
    shown = (await c.get(f"/api/projects/{pid}/changes")).json()["changes"]
    (line,) = [x for x in shown if x["id"] == change.id]
    assert (line["actor"], line["reason"]) == ("agent", "More runs failed on v2 than on v1.")
    row = await _autonomy(app, pid)
    assert (row.standing, row.clean_releases) == ("suggest", 0)
    assert row.last_rollback_at is not None and row.paused_after_rollbacks is False
    kinds = [n.kind for n in await _notices(app, pid)]
    assert kinds == ["rolled_back"]
    items = await _rollback_items(app, pid)
    assert 0 < len(items) <= 5
    assert {(i.rating, i.status, i.label, i.version_number) for i in items} == {
        ("down", "received", "unlabelled", 2)
    }
    # the rollback is not itself watched, and the next tick does nothing more
    await watch.advance(app, pid, _now())
    assert len(await _watches(app, pid)) == 1
    assert [n.kind for n in await _notices(app, pid)] == ["rolled_back"]
    await c.aclose()


async def test_owner_rebuild_that_gets_worse_is_reported_not_undone(app):
    pid, owner, _b1, _b2 = await _agent(app, kind="plan")
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)
    await watch.advance(app, pid, _now())
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.kind, w.stage) == ("owner", "watching")
    assert w.state.get("reported") is True
    assert await _current(app, pid) == 2
    (n,) = await _notices(app, pid)
    assert n.kind == "watch_report" and n.email_status == "none"
    assert "More runs failed on v2 than on v1." in n.body
    # its window closes by the usual rule
    await watch.advance(app, pid, released + timedelta(days=7, minutes=1))
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "clean")
    assert await _current(app, pid) == 2
    assert len(await _notices(app, pid)) == 2


async def test_owner_deploy_during_a_watch_replaces_it(app):
    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.kind, w.stage) == ("rules", "watching")

    # the owner pins v1 (an undeployed revert writes no event); bad v2 runs come in late:
    # the agent never rolls back to... anything: the owner moved off v2
    async with app.state.sessionmaker() as s:
        v1, _v2 = await _versions(s, pid)
        (await s.get(Project, pid)).current_version_id = v1.id
        await s.commit()
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=10)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "replaced")
    assert await _current(app, pid) == 1
    assert await _rollback_items(app, pid) == []
    assert [n.kind for n in await _notices(app, pid)] == []

    # a new deploy event from the owner while a watch is open: replaced, and a new watch
    pid, owner, _b1, _b2 = await _agent(app)
    await _released(app, pid, owner, released)
    await watch.advance(app, pid, _now())
    await _event(app, pid, owner, 1, _now() - timedelta(minutes=5))
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=10)
    await watch.advance(app, pid, _now())
    first, second = await _watches(app, pid)
    assert (first.version_number, first.outcome) == (2, "replaced")
    assert (second.version_number, second.previous_number, second.kind) == (1, 2, "owner")
    assert second.stage == "watching"
    assert await _rollback_items(app, pid) == []


async def test_failed_rollback_redeploy_is_reported_once(
    app,
    upstream_mock,
    fake_target,
    agents,  # noqa: F811
):
    from zerolag.runtime.target import BuildFailed

    Upstream(upstream_mock)
    c, owner = await login(app)
    pid, first = await ready_project(app, owner)
    _b1, _b2 = await _two_ready_versions(app, owner, pid, first)
    async with app.state.sessionmaker() as s:
        _v1, v2 = await _versions(s, pid)
        v2.kind = "improve"
        await s.commit()
    await deploy_now(app, c, pid)  # v2
    released = _now() - timedelta(hours=3)
    async with app.state.sessionmaker() as s:
        (e2,) = list(await s.scalars(select(DeployEvent).where(DeployEvent.project_id == pid)))
        e2.at = released
        await s.commit()
    await _event(app, pid, owner, 1, released - timedelta(days=10))
    await _runs(app, pid, 1, released - timedelta(days=3), 20, failed=1)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)

    # Docker lost the container and the image can't be built again
    del fake_target.containers["zl-deployed-refund-helper"]
    app.state.agent_images.clear()

    async def broken(tag: str, files: dict[str, str]) -> str:
        raise BuildFailed("pip exploded")

    fake_target.build = broken
    await watch.advance(app, pid, _now())
    await settle_all(app)
    await watch.advance(app, pid, _now())
    await settle_all(app)
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "rollback_failed")
    assert await _current(app, pid) == 1  # left pinned on the previous version
    assert [n.kind for n in await _notices(app, pid)] == ["rollback_failed"]
    assert (await _autonomy(app, pid)).standing == "suggest"
    await c.aclose()


async def test_second_rollback_within_14_days_pauses(app):
    pid, owner, _b1, _b2 = await _agent(app)
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, owner)
        row.last_rollback_at = _now() - timedelta(days=10)
        await s.commit()
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert w.outcome == "rolled_back"
    row = await _autonomy(app, pid)
    assert row.paused_after_rollbacks is True and row.standing == "suggest"
    assert sorted(n.kind for n in await _notices(app, pid)) == ["paused", "rolled_back"]

    # a rollback 20 days after the last one doesn't pause
    pid, owner, _b1, _b2 = await _agent(app)
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, owner)
        row.last_rollback_at = _now() - timedelta(days=20)
        await s.commit()
        assert await store.demote(s, pid, _now()) is False
        await s.commit()
    assert (await _autonomy(app, pid)).paused_after_rollbacks is False


async def test_owner_undo_demotes(app):
    clients: list = []
    pid, owner, _b1, _b2 = await _agent(app, clients=clients)
    (c,) = clients
    async with app.state.sessionmaker() as s:
        row = await store.ensure_row(s, pid, owner)
        row.standing, row.clean_releases = "automatic", 4
        await s.commit()
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await watch.advance(app, pid, _now())
    r = await c.post(f"/api/projects/{pid}/changes/revert", json={"version": 1})
    assert r.status_code == 200, r.text
    await c.aclose()
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "undone")
    row = await _autonomy(app, pid)
    assert (row.standing, row.clean_releases) == ("suggest", 0)
    assert row.last_rollback_at is not None
    async with app.state.sessionmaker() as s:
        change = await s.scalar(
            select(AgentChange).where(AgentChange.project_id == pid, AgentChange.kind == "revert")
        )
    assert (change.actor, change.summary) == ("owner", "Reverted to v1.")


async def test_rollback_feedback_never_becomes_an_anchor(app):
    pid, owner, _b1, _b2 = await _agent(app)
    async with app.state.sessionmaker() as s:
        for n in range(4):
            s.add(
                FeedbackItem(
                    project_id=pid,
                    owner_id=owner,
                    source="rollback",
                    run_id=f"r{n}",
                    rating="down",
                    content_ciphertext=fb_store.seal_content(
                        {"correction": "Do better.", "input": "hi", "output": "no"},
                        app.state.settings,
                    ),
                )
            )
        await s.commit()
        assert await load_anchors(s, app.state.settings, pid) == []


async def test_owner_rebuild_during_a_rollback_stands(app, monkeypatch):
    from test_generate_runner import package

    from zerolag.generate.models import Build, BuildFile

    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=6)
    real = watch._bad_contents

    async def owner_rebuilds(*args, **kwargs):
        # the owner's rebuild finishes after the rollback checked the current version
        files, _ = package()
        async with app.state.sessionmaker() as s:
            b3 = Build(project_id=pid, owner_id=owner, prd_version=1, status="ready")
            s.add(b3)
            await s.flush()
            s.add_all(BuildFile(build_id=b3.id, path=k, content=v) for k, v in files.items())
            await versions_store.add_version(s, b3, "plan", app.state.settings)
            await s.commit()
        return await real(*args, **kwargs)

    monkeypatch.setattr(watch, "_bad_contents", owner_rebuilds)
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.stage, w.outcome) == ("closed", "replaced")
    assert await _current(app, pid) == 3  # the owner's build stands
    assert await _notices(app, pid) == []
    assert await _rollback_items(app, pid) == []
    row = await _autonomy(app, pid)  # not demoted (the version made its default row)
    assert row is not None and row.last_rollback_at is None and row.clean_releases == 0
    async with app.state.sessionmaker() as s:
        reverts = list(
            await s.scalars(
                select(AgentChange).where(
                    AgentChange.project_id == pid, AgentChange.kind == "revert"
                )
            )
        )
    assert reverts == []


async def test_an_agent_whose_runs_are_not_read_gets_no_watch(app):
    """A long-running (`task`) agent's runs aren't collected, so a watch could only ever say
    "0 of 30" and then "wasn't used enough": none is opened."""
    from zerolag.builder.models import PrdVersion

    pid, owner, _b1, _b2 = await _agent(app, kind="plan")
    async with app.state.sessionmaker() as s:
        prd = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        prd.data = {**prd.data, "template": "task"}
        await store.ensure_row(s, pid, owner)
        await s.commit()
    released = _now() - timedelta(hours=3)
    await _event(app, pid, owner, 1, released - timedelta(days=10))
    await _event(app, pid, owner, 2, released)
    await watch.advance(app, pid, _now())
    await watch.advance(app, pid, released + timedelta(days=7, minutes=1))
    assert await _watches(app, pid) == []
    assert await _notices(app, pid) == []


# --- plan 3 carry-overs -----------------------------------------------------------------------


async def test_tiny_baseline_never_rolls_back(app):
    """The previous version ran only 19 times before the release: too few to judge a rollback
    on (owner decision 2026-12-14). The watch reports instead, once."""
    pid, owner, _b1, _b2 = await _agent(app)
    released = _now() - timedelta(hours=3)
    await _released(app, pid, owner, released, base_runs=19, base_failed=0)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 20, failed=15)
    await watch.advance(app, pid, _now())
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert (w.kind, w.stage) == ("rules", "watching")
    assert await _current(app, pid) == 2
    assert await _rollback_items(app, pid) == []
    assert (await _autonomy(app, pid)) is None or (await _autonomy(app, pid)).standing == "suggest"
    (n,) = await _notices(app, pid)
    assert n.kind == "watch_report" and n.email_status == "none"
    assert "More runs failed on v2 than on v1." in n.body
    assert "19" in n.body


async def test_a_worse_release_kept_for_a_thin_baseline_isnt_clean(app):
    """Reported worse but not rolled back (v1 ran only 19 times): the release finishes its
    window, but it doesn't count as clean nor move the agent towards Automatic. A release the
    agent made by itself is reported by email too (needs_you), in Zerolag's own words."""
    pid, owner, _b1, _b2 = await _agent(app)
    async with app.state.sessionmaker() as s:
        imp = await s.scalar(select(Improvement).where(Improvement.project_id == pid))
        imp.released_by = "agent"
        row = await store.ensure_row(s, pid, owner)
        row.clean_releases = 2  # one more clean release would promote a ready agent
        await s.commit()
    released = _now() - timedelta(hours=25)
    await _released(app, pid, owner, released, base_runs=19, base_failed=0)
    await _runs(app, pid, 2, released + timedelta(minutes=1), 30, failed=15)
    await watch.advance(app, pid, _now())
    await watch.advance(app, pid, _now())
    (w,) = await _watches(app, pid)
    assert w.stage == "closed"
    assert (await _autonomy(app, pid)).clean_releases == 2
    assert (await _autonomy(app, pid)).standing == "suggest"
    found = await _notices(app, pid)
    (needs,) = [n for n in found if n.kind == "needs_you"]
    assert "More runs failed on v2 than on v1." in needs.body and "19" in needs.body
    assert not [n for n in found if n.kind == "watch_report" and "didn't go back" in n.body]
