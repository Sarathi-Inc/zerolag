"""Level 8 plan 3, Task 5: drift with every saved test passing turns the owner's own corrections
into tests and leaves a few bad runs for the owner; the agent never writes an expected
answer."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_improve_run import FakeRuns, _key, _setup  # noqa: F401  (fixture)

from zerolag.autonomy.models import AgentRun, Notice
from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.improve import run as improve_run
from zerolag.improve import start as improve_start
from zerolag.improve.anchors import load_anchors
from zerolag.improve.models import Improvement
from zerolag.versions.models import AgentChange, SavedCase

ALL_PASS = {"a": True, "b": True, "c": True}


def _now() -> datetime:
    return datetime.now(UTC)


async def _agent(app, monkeypatch):
    fr = FakeRuns(ALL_PASS)
    c, oid, pid, v2, _fb, _judge = await _setup(app, monkeypatch, fr)
    await c.aclose()
    return oid, pid, v2


async def _item(
    app,
    pid,
    oid,
    *,
    source="owner",
    status="case_waiting",
    correction: str | None = "Say the refund takes 5 days.",
    text="When is my refund coming?",
    run_id=None,
    rating="down",
) -> str:
    settings = app.state.settings
    content = {"correction": correction, "input": text, "output": "Soon.", "history": []}
    draft = {"example": 0, "input": text, "checks": [{"kind": "contains", "value": "5 days"}]}
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(
            project_id=pid,
            owner_id=oid,
            source=source,
            origin="activity" if source == "owner" else None,
            agent_feedback_id=None if source == "owner" else f"f_{text}",
            run_id=run_id or f"run_{text}",
            rating=rating,
            label="fix",
            status=status,
            content_ciphertext=fb_store.seal_content(content, settings),
            draft_ciphertext=fb_store.seal_content(draft, settings),
        )
        s.add(item)
        await s.commit()
        return item.id


async def _drift(app, pid, trigger="drift") -> Improvement:
    row = await improve_start.start(app, pid, trigger)
    await asyncio.wait_for(improve_run.wait_idle(), 30)
    async with app.state.sessionmaker() as s:
        return await s.get(Improvement, row.id)


async def _get(app, item_id) -> FeedbackItem:
    async with app.state.sessionmaker() as s:
        return await s.get(FeedbackItem, item_id)


async def _notices(app, pid) -> list[Notice]:
    async with app.state.sessionmaker() as s:
        return list(await s.scalars(select(Notice).where(Notice.project_id == pid)))


async def _bad_runs(app, pid, version, n_failed, prefix="bad") -> list[str]:
    ids = []
    async with app.state.sessionmaker() as s:
        for i in range(n_failed):
            run_id = f"{prefix}{i}"
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=run_id,
                    version_number=version,
                    created_at=_now() - timedelta(days=1, minutes=i),
                    failed=True,
                )
            )
            ids.append(run_id)
        await s.commit()
    return ids


async def test_owner_corrections_become_learn_cases(app, monkeypatch):
    oid, pid, _v2 = await _agent(app, monkeypatch)
    fixed = await _item(app, pid, oid)
    bare = await _item(app, pid, oid, correction=None, text="Where is my order?")
    row = await _drift(app, pid)
    assert (row.status, row.error) == ("failed", improve_run.NOTHING_TO_IMPROVE)

    item = await _get(app, fixed)
    assert item.status == "case_added" and item.case_id is not None
    async with app.state.sessionmaker() as s:
        case = await s.get(SavedCase, item.case_id)
        change = await s.scalar(
            select(AgentChange)
            .where(AgentChange.project_id == pid, AgentChange.kind == "case_added")
            .order_by(AgentChange.created_at.desc())
            .limit(1)
        )
    # the owner's "Add as test", with the case drafted from the owner's correction
    assert (case.source, case.pool) == ("feedback", "learn")
    assert change.summary == "Added a saved test case from feedback."
    # a thumbs-down without a correction stays for the owner
    assert (await _get(app, bare)).status == "case_waiting"
    (notice,) = await _notices(app, pid)
    assert notice.kind == "drift" and notice.email_status == "none"
    assert notice.title == "Refund is doing worse than it used to"
    assert notice.body == (
        "Refund is doing worse than it used to, but every saved test passes. Zerolag added 1 of "
        "your corrections as tests and left 0 runs in its inbox for you to look at."
    )

    # an improvement the owner started finds nothing either: nothing more happens
    await _item(app, pid, oid, text="Can I pay later?")
    await _drift(app, pid, trigger="owner")
    assert len(await _notices(app, pid)) == 1


async def test_caller_feedback_never_becomes_a_case_by_itself(app, monkeypatch):
    oid, pid, _v2 = await _agent(app, monkeypatch)
    caller = await _item(app, pid, oid, source="caller")
    await _drift(app, pid)
    item = await _get(app, caller)
    assert (item.status, item.case_id) == ("case_waiting", None)
    (notice,) = await _notices(app, pid)
    assert "added 0 of your corrections" in notice.body


async def test_other_bad_runs_become_drift_items(app, monkeypatch):
    oid, pid, v2 = await _agent(app, monkeypatch)
    bad = await _bad_runs(app, pid, v2.number, 7)
    # a run the owner already rated isn't left again
    await _item(app, pid, oid, run_id=bad[0], status="dismissed")
    await _drift(app, pid)
    async with app.state.sessionmaker() as s:
        items = list(
            await s.scalars(
                select(FeedbackItem).where(
                    FeedbackItem.project_id == pid, FeedbackItem.source == "drift"
                )
            )
        )
    assert len(items) == 5
    assert bad[0] not in {i.run_id for i in items}
    assert {(i.rating, i.status, i.label, i.version_number) for i in items} == {
        ("down", "received", "unlabelled", v2.number)
    }
    (notice,) = await _notices(app, pid)
    assert notice.body.endswith("left 5 runs in its inbox for you to look at.")


async def test_drift_items_are_never_anchors(app, monkeypatch):
    oid, pid, v2 = await _agent(app, monkeypatch)
    await _bad_runs(app, pid, v2.number, 3)
    await _drift(app, pid)
    settings = app.state.settings
    async with app.state.sessionmaker() as s:
        items = list(
            await s.scalars(
                select(FeedbackItem).where(
                    FeedbackItem.project_id == pid, FeedbackItem.source == "drift"
                )
            )
        )
        assert len(items) == 3
        for item in items:  # even with text and a correction, they never anchor
            item.content_ciphertext = fb_store.seal_content(
                {"input": "x", "output": "y", "correction": "z"}, settings
            )
        await s.commit()
        assert await load_anchors(s, settings, pid) == []
    assert oid
