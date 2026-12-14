"""Level 8: anchors are the owner's own ratings; the scorer must agree with them."""

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_generate_build import _login, _project

from zerolag.feedback import store as fb_store
from zerolag.feedback.models import FeedbackItem
from zerolag.improve import anchors as anchors_mod
from zerolag.improve.anchors import (
    MIN_AGREEMENT,
    MIN_ANCHORS,
    Anchor,
    anchor_agreement,
    load_anchors,
)


@pytest.fixture(autouse=True)
def _key(app):
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _ids(app):
    _c, oid = await _login(app)
    return oid, await _project(app, oid)


async def _add(app, pid, oid, items):
    """items: [(name, source, rating, content)], oldest first -> {name: id}"""
    out = {}
    start = datetime.now(UTC) - timedelta(hours=1)
    async with app.state.sessionmaker() as s:
        for n, (name, source, rating, content) in enumerate(items):
            item = FeedbackItem(
                project_id=pid, owner_id=oid, source=source, run_id=f"run_{name}",
                rating=rating, content_ciphertext=fb_store.seal_content(content, app.state.settings),
                created_at=start + timedelta(minutes=n),
            )  # fmt: skip
            s.add(item)
            await s.flush()
            out[name] = item.id
        await s.commit()
    return out


def test_thresholds():
    assert (MIN_ANCHORS, MIN_AGREEMENT) == (3, 0.9)


async def test_load_anchors_uses_owner_ratings_only(app):
    oid, pid = await _ids(app)
    ok = {"input": "hi", "output": "hello"}
    ids = await _add(
        app,
        pid,
        oid,
        [
            ("up", "owner", "up", ok),
            ("down_fixed", "owner", "down", {**ok, "correction": "Say sorry."}),
            ("down_bare", "owner", "down", {**ok, "correction": "  "}),
            ("caller", "caller", "up", ok),
            ("no_output", "owner", "up", {"input": "hi"}),
            ("gone", "owner", "up", {**ok, "gone": True}),
            ("chat", "owner", "up", {"input": [{"role": "user", "content": "x"}], "output": "y"}),
        ],
    )
    async with app.state.sessionmaker() as db:
        got = await load_anchors(db, app.state.settings, pid)
    assert got == [
        Anchor(ids["chat"], [{"role": "user", "content": "x"}], "y", True),
        Anchor(ids["down_fixed"], "hi", "hello", False),
        Anchor(ids["up"], "hi", "hello", True),
    ]
    async with app.state.sessionmaker() as db:
        assert [a.item_id for a in await load_anchors(db, app.state.settings, pid, limit=1)] == [
            ids["chat"]
        ]


async def test_load_anchors_skips_unreadable_items(app):
    oid, pid = await _ids(app)
    await _add(app, pid, oid, [("up", "owner", "up", {"input": "hi", "output": "hello"})])
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    async with app.state.sessionmaker() as db:
        assert await load_anchors(db, app.state.settings, pid) == []


async def test_anchor_agreement_counts_score_three_as_pass(app, monkeypatch):
    oid, pid = await _ids(app)
    scores = iter([5, 2, None])
    seen = []

    async def fake_score(app_, owner_id, job, case_input, output, rubric=None, project_id=None):
        seen.append((owner_id, job, case_input, output, project_id))
        return next(scores)

    monkeypatch.setattr(anchors_mod, "score_reply", fake_score)
    anchors = [
        Anchor("a", "in a", "out a", True),
        Anchor("b", "in b", "out b", False),
        Anchor("c", "in c", "out c", True),
    ]
    assert await anchor_agreement(app, oid, pid, "job", anchors) == (2, 2)
    assert seen[0] == (oid, "job", "in a", "out a", pid)


async def test_anchor_agreement_counts_disagreement(app, monkeypatch):
    oid, pid = await _ids(app)
    scores = iter([3, 3, None])

    async def fake_score(*a, **k):
        return next(scores)

    monkeypatch.setattr(anchors_mod, "score_reply", fake_score)
    anchors = [
        Anchor("a", "i", "o", True),
        Anchor("b", "i", "o", False),
        Anchor("c", "i", "o", True),
    ]
    assert await anchor_agreement(app, oid, pid, "job", anchors) == (1, 2)


async def test_fewer_than_three_anchors_not_scored(app, monkeypatch):
    oid, pid = await _ids(app)
    calls = []

    async def fake_score(*a, **k):
        calls.append(a)
        return 5

    monkeypatch.setattr(anchors_mod, "score_reply", fake_score)
    two = [Anchor("a", "i", "o", True), Anchor("b", "i", "o", False)]
    assert await anchor_agreement(app, oid, pid, "job", two) is None
    assert await anchor_agreement(app, oid, pid, "job", []) is None
    assert calls == []
