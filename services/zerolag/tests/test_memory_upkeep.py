"""Level 6 plan 2, Task 4: daily memory upkeep merges duplicates and suggests closing conflicts.
The model is a fake; no network."""

import json
import math
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, update

from zerolag.accounts.models import User
from zerolag.assistant.runtime import ModelError, ModelReply
from zerolag.config import Settings
from zerolag.memory import checks, upkeep
from zerolag.memory.models import Memory, MemoryEvent
from zerolag.models_catalog.catalog import NoModelForTier
from zerolag.proxy.tokens import ModelToken

PW = "correct-horse-battery"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


@pytest_asyncio.fixture
async def mapp(app, monkeypatch):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    monkeypatch.setattr(upkeep, "small_model", lambda app: "small-test-model")
    return app


def _vec(cos: float) -> list[float]:
    """A unit vector whose cosine with `_vec(1.0)` is `cos`."""
    v = [0.0] * 768
    v[0] = cos
    v[1] = math.sqrt(max(0.0, 1 - cos * cos))
    return v


class FakeCall:
    """Returns canned reply texts in order (or raises one), recording each request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, model, system, messages, tools, max_tokens) -> ModelReply:
        self.calls.append(
            {
                "model": model,
                "system": system,
                "messages": messages,
                "tools": tools,
                "max_tokens": max_tokens,
            }
        )
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return ModelReply(content=[{"type": "text", "text": reply}])


def _verdicts(*pairs: tuple[int, str]) -> dict:
    return {"pairs": [{"n": n, "verdict": v} for n, v in pairs]}


async def _user(app, email="up@example.com", **kw) -> str:
    async with app.state.sessionmaker() as s:
        user = User(email=email, password_hash="x", **kw)
        s.add(user)
        await s.commit()
        return user.id


async def _signup(app, email: str) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _put(app, owner_id: str, text: str, cos: float = 1.0, **kw) -> str:
    base = {
        "kind": "fact",
        "applies_to": "always",
        "basis": "stated",
        "source_kind": "chat",
        "status": "active",
        "embedding": _vec(cos),
    }
    async with app.state.sessionmaker() as s:
        row = Memory(owner_id=owner_id, text=text, text_hash=checks.text_hash(text), **(base | kw))
        s.add(row)
        await s.commit()
        return row.id


async def _rows(app, owner_id: str) -> list[Memory]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(select(Memory).where(Memory.owner_id == owner_id).order_by(Memory.id))
        )


async def _events(app, owner_id: str, event: str) -> list[MemoryEvent]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(MemoryEvent).where(
                    MemoryEvent.owner_id == owner_id, MemoryEvent.event == event
                )
            )
        )


async def _pairs(app, owner_id: str, since=None) -> list[tuple[Memory, Memory]]:
    async with app.state.sessionmaker() as s:
        return await upkeep.candidate_pairs(s, owner_id, since, cosine=0.80, limit=20)


async def _classify_apply(app, owner_id: str, call: FakeCall) -> tuple[int, int]:
    async with app.state.sessionmaker() as s:
        pairs = await upkeep.candidate_pairs(s, owner_id, None, cosine=0.80, limit=20)
        verdicts = await upkeep.classify(call, "small-test-model", pairs)
        result = await upkeep.apply(s, owner_id, pairs, verdicts, settings=app.state.settings)
        await s.commit()
        return result


async def _upkept_at(app, owner_id: str) -> datetime | None:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(User.memory_upkept_at).where(User.id == owner_id))


def _factory(call: FakeCall, seen: list[str] | None = None):
    def make(app, plaintext: str):
        if seen is not None:
            seen.append(plaintext)
        return call

    return make


# --- candidate pairs --------------------------------------------------------------------------


async def test_candidate_pairs_skip_locked_and_other_scopes(mapp) -> None:
    owner = await _user(mapp)
    other = await _user(mapp, "other@example.com")
    a = await _put(mapp, owner, "Lives in a small town", 1.0)
    b = await _put(mapp, owner, "Lives in a small village", 0.95)
    await _put(mapp, owner, "Locked twin", 0.99, locked=True)
    await _put(mapp, owner, "Other scope twin", 0.99, applies_to="agent:agt_1")
    await _put(mapp, owner, "Waiting twin", 0.99, status="waiting")
    await _put(mapp, owner, "Expired twin", 0.99, expires_at=datetime.now(UTC) - timedelta(days=1))
    await _put(mapp, owner, "Far away fact", 0.5)
    await _put(mapp, other, "Another person's twin", 0.99)

    pairs = await _pairs(mapp, owner)
    assert [(x.id, y.id) for x, y in pairs] == [tuple(sorted((a, b)))]

    # `since`: only pairs where one side changed after it.
    assert await _pairs(mapp, owner, datetime.now(UTC) + timedelta(minutes=1)) == []
    assert len(await _pairs(mapp, owner, datetime.now(UTC) - timedelta(minutes=1))) == 1


async def test_candidate_pairs_highest_cosine_first_and_limited(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Base fact", 1.0)
    await _put(mapp, owner, "Close fact", 0.99)
    await _put(mapp, owner, "Nearer fact", 0.85)
    pairs = await _pairs(mapp, owner)
    texts = [{x.text, y.text} for x, y in pairs]
    assert texts[0] == {"Base fact", "Close fact"}
    assert all(x.id < y.id for x, y in pairs)
    async with mapp.state.sessionmaker() as s:
        assert len(await upkeep.candidate_pairs(s, owner, None, cosine=0.80, limit=1)) == 1


# --- classify ---------------------------------------------------------------------------------


async def test_classify_prompt_is_data_and_escaped(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Likes <b>bold</b> titles", 1.0)
    await _put(mapp, owner, "Likes bold titles", 0.97)
    pairs = await _pairs(mapp, owner)
    call = FakeCall(_verdicts((1, "same")))
    assert await upkeep.classify(call, "small-test-model", pairs) == {1: "same"}
    sent = call.calls[0]
    assert sent["tools"] == [] and sent["max_tokens"] == 1500
    assert sent["model"] == "small-test-model"
    assert "data about one person" in sent["system"]
    body = sent["messages"][0]["content"]
    assert "<memory>" in body and "</memory>" in body
    assert "<b>" not in body and "&lt;b>bold&lt;/b>" in body


# --- apply ------------------------------------------------------------------------------------


async def test_same_merges_keeping_stated_text_verbatim(mapp) -> None:
    owner = await _user(mapp)
    stated = await _put(mapp, owner, "Prefers tea in the morning", 1.0)
    inferred = await _put(
        mapp,
        owner,
        "Prefers tea in the mornings",
        0.97,
        basis="inferred",
        sensitive=True,
        expires_at=None,
    )
    call = FakeCall(_verdicts((1, "same")))
    assert await _classify_apply(mapp, owner, call) == (1, 0)

    rows = await _rows(mapp, owner)
    assert [r.id for r in rows] == [stated]
    assert rows[0].text == "Prefers tea in the morning"
    assert rows[0].sensitive is True and rows[0].expires_at is None
    merged = await _events(mapp, owner, "merged")
    assert len(merged) == 1
    assert merged[0].memory_id == inferred and merged[0].actor == "system"
    assert merged[0].text_hash == checks.text_hash("Prefers tea in the mornings")


async def test_same_keeps_the_more_recent_and_later_expiry(mapp) -> None:
    owner = await _user(mapp)
    soon = datetime.now(UTC) + timedelta(days=3)
    later = datetime.now(UTC) + timedelta(days=30)
    old = await _put(mapp, owner, "Older wording", 1.0, expires_at=later)
    new = await _put(mapp, owner, "Newer wording", 0.97, expires_at=soon)
    async with mapp.state.sessionmaker() as s:
        await s.execute(
            update(Memory)
            .where(Memory.id == old)
            .values(updated_at=datetime.now(UTC) - timedelta(days=2))
        )
        await s.commit()
    assert await _classify_apply(mapp, owner, FakeCall(_verdicts((1, "same")))) == (1, 0)
    rows = await _rows(mapp, owner)
    assert [r.id for r in rows] == [new]
    assert rows[0].expires_at == later


async def test_conflict_creates_close_suggestion_not_change(mapp) -> None:
    owner = await _user(mapp)
    older = await _put(
        mapp, owner, "Works at the old firm", 1.0, valid_from=datetime.now(UTC) - timedelta(days=9)
    )
    newer = await _put(mapp, owner, "Works at the new firm", 0.9)
    call = FakeCall(_verdicts((1, "conflict")), _verdicts((1, "conflict")))
    assert await _classify_apply(mapp, owner, call) == (0, 1)
    # A second run doesn't add another suggestion for the same fact.
    assert await _classify_apply(mapp, owner, call) == (0, 0)

    rows = {r.id: r for r in await _rows(mapp, owner)}
    assert rows[older].status == "active" and rows[newer].status == "active"
    waiting = [r for r in rows.values() if r.status == "waiting"]
    assert len(waiting) == 1
    w = waiting[0]
    assert w.closes is True and w.removes_id == older and w.related_id == newer
    assert w.text == "Works at the old firm" and w.source_kind == "upkeep"
    assert w.text_hash == rows[older].text_hash
    assert len(await _events(mapp, owner, "suggested")) == 1


async def test_approving_close_suggestion_closes_older(mapp) -> None:
    c, owner = await _signup(mapp, "close@example.com")
    older = await _put(
        mapp, owner, "Drives a red car", 1.0, valid_from=datetime.now(UTC) - timedelta(days=9)
    )
    newer = await _put(mapp, owner, "Drives a blue car", 0.9)
    await _classify_apply(mapp, owner, FakeCall(_verdicts((1, "conflict"))))
    suggestion = next(r for r in await _rows(mapp, owner) if r.status == "waiting")

    listed = (await c.get("/api/memory", params={"status": "waiting"})).json()["memories"]
    assert listed[0]["closes"] is True
    assert listed[0]["conflicts_with"] == "Drives a blue car"
    plain = (await c.get("/api/memory", params={"status": "active"})).json()["memories"]
    assert all(m["closes"] is False and m["conflicts_with"] is None for m in plain)

    assert (await c.post(f"/api/memory/{suggestion.id}/approve", json={})).status_code == 200
    rows = {r.id: r for r in await _rows(mapp, owner)}
    assert set(rows) == {older, newer}
    assert rows[older].status == "closed" and rows[older].valid_to is not None
    assert rows[newer].status == "active" and rows[newer].replaces_id == older
    assert {e.event for e in await _events(mapp, owner, "approved")} == {"approved"}
    assert [e.memory_id for e in await _events(mapp, owner, "closed")] == [older]

    exported = (await c.get("/api/memory/export")).json()["memories"]
    assert {m["text"]: m["status"] for m in exported} == {
        "Drives a red car": "closed",
        "Drives a blue car": "active",
    }


async def test_approving_close_suggestion_on_changed_target_is_stale(mapp) -> None:
    c, owner = await _signup(mapp, "stale@example.com")
    older = await _put(
        mapp, owner, "Has one cat", 1.0, valid_from=datetime.now(UTC) - timedelta(days=9)
    )
    await _put(mapp, owner, "Has two cats", 0.9)
    await _classify_apply(mapp, owner, FakeCall(_verdicts((1, "conflict"))))
    suggestion = next(r for r in await _rows(mapp, owner) if r.status == "waiting")
    async with mapp.state.sessionmaker() as s:
        await s.execute(update(Memory).where(Memory.id == older).values(status="closed"))
        await s.commit()
    r = await c.post(f"/api/memory/{suggestion.id}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"] == "This memory has already changed."


async def test_close_suggestions_expire_like_other_waiting_rows(mapp) -> None:
    from zerolag.memory import store

    owner = await _user(mapp)
    await _put(mapp, owner, "Uses a laptop", 1.0, valid_from=datetime.now(UTC) - timedelta(days=9))
    await _put(mapp, owner, "Uses a desktop", 0.9)
    await _classify_apply(mapp, owner, FakeCall(_verdicts((1, "conflict"))))
    async with mapp.state.sessionmaker() as s:
        n = await store.expire(
            s, datetime.now(UTC) + timedelta(days=15), settings=mapp.state.settings
        )
        await s.commit()
    assert n == 1
    assert {r.status for r in await _rows(mapp, owner)} == {"active"}


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        {"pairs": [{"n": 99, "verdict": "same"}]},
        {"pairs": [{"n": 1, "verdict": "delete"}]},
        {"pairs": [{"n": 1, "verdict": "same", "text": "Has a secret new fact"}]},
        {"pairs": [{"n": True, "verdict": "same"}]},
        {"pairs": "same"},
        ["same"],
    ],
)
async def test_hostile_reply_changes_nothing(mapp, reply) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Enjoys hiking", 1.0)
    await _put(mapp, owner, "Enjoys hikes", 0.97, basis="inferred")
    before = [(r.id, r.text, r.status) for r in await _rows(mapp, owner)]
    assert await _classify_apply(mapp, owner, FakeCall(reply)) == (0, 0)
    assert [(r.id, r.text, r.status) for r in await _rows(mapp, owner)] == before
    assert await _events(mapp, owner, "merged") == []
    assert await _events(mapp, owner, "suggested") == []


async def test_apply_skips_a_pair_that_became_locked(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Reads at night", 1.0)
    b = await _put(mapp, owner, "Reads at nighttime", 0.97, basis="inferred")
    async with mapp.state.sessionmaker() as s:
        pairs = await upkeep.candidate_pairs(s, owner, None, cosine=0.80, limit=20)
        verdicts = await upkeep.classify(FakeCall(_verdicts((1, "same"))), "m", pairs)
        async with mapp.state.sessionmaker() as s2:
            await s2.execute(update(Memory).where(Memory.id == b).values(locked=True))
            await s2.commit()
        assert await upkeep.apply(s, owner, pairs, verdicts, settings=mapp.state.settings) == (0, 0)
        await s.commit()
    assert len(await _rows(mapp, owner)) == 2


# --- run --------------------------------------------------------------------------------------


async def test_run_skips_unchanged_owner_and_makes_no_call(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Has a garden", 1.0)
    await _put(mapp, owner, "Owns a boat", 0.1)
    # Nothing is close enough: marked upkept, no model call.
    call = FakeCall()
    now = datetime.now(UTC)
    await upkeep.run(mapp, now, caller_factory=_factory(call))
    assert call.calls == []
    assert await _upkept_at(mapp, owner) == now

    # Nothing changed since: not even looked at.
    later = now + timedelta(days=1)
    await upkeep.run(mapp, later, caller_factory=_factory(call))
    assert await _upkept_at(mapp, owner) == now

    # A single fact, never upkept: not due.
    lone = await _user(mapp, "lone@example.com")
    await _put(mapp, lone, "Only fact", 1.0)
    await upkeep.run(mapp, later, caller_factory=_factory(call))
    assert await _upkept_at(mapp, lone) is None
    assert call.calls == []


async def test_run_skips_owner_with_memory_off(mapp) -> None:
    owner = await _user(mapp, memory_enabled=False)
    await _put(mapp, owner, "Twin one", 1.0)
    await _put(mapp, owner, "Twin two", 0.97)
    call = FakeCall()
    await upkeep.run(mapp, datetime.now(UTC), caller_factory=_factory(call))
    assert call.calls == [] and await _upkept_at(mapp, owner) is None


async def test_run_model_error_still_marks_upkept_at(mapp) -> None:
    """A failed model call changes nothing for that owner but still marks them, so failing
    owners don't stay first in the queue; the other owner is upkept as usual."""
    first = await _user(mapp, "first@example.com")
    second = await _user(mapp, "second@example.com")
    for owner in (first, second):
        await _put(mapp, owner, "Speaks French", 1.0)
        await _put(mapp, owner, "Speaks some French", 0.97, basis="inferred")

    order: list[str] = []

    def factory(app, plaintext):
        async def call(model, system, messages, tools, max_tokens):
            order.append(plaintext)
            if len(order) == 1:
                raise ModelError("cap reached")
            return ModelReply(
                content=[{"type": "text", "text": json.dumps(_verdicts((1, "same")))}]
            )

        return call

    now = datetime.now(UTC)
    await upkeep.run(mapp, now, caller_factory=factory)
    assert len(order) == 2
    upkept = {o: await _upkept_at(mapp, o) for o in (first, second)}
    assert upkept == {first: now, second: now}
    rows = sorted([len(await _rows(mapp, o)) for o in (first, second)])
    assert rows == [1, 2]  # one merged; the failed owner's facts are untouched

    # Nothing changed for the failed owner since: the next run doesn't call the model.
    order.clear()
    await upkeep.run(mapp, now + timedelta(days=1), caller_factory=factory)
    assert order == []


async def test_run_without_small_model_does_nothing(mapp, monkeypatch, caplog) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Likes tea", 1.0)
    await _put(mapp, owner, "Likes the tea", 0.97)

    def no_model(app):
        raise NoModelForTier("small")

    monkeypatch.setattr(upkeep, "small_model", no_model)
    call = FakeCall()
    with caplog.at_level("WARNING", logger=upkeep.log.name):
        await upkeep.run(mapp, datetime.now(UTC), caller_factory=_factory(call))
    assert call.calls == [] and await _upkept_at(mapp, owner) is None
    warnings = [r for r in caplog.records if r.name == upkeep.log.name]
    assert len(warnings) == 1 and warnings[0].levelname == "WARNING"


async def test_run_other_exception_does_not_stop_others(mapp) -> None:
    first = await _user(mapp, "a1@example.com")
    second = await _user(mapp, "a2@example.com")
    for owner in (first, second):
        await _put(mapp, owner, "Plays chess", 1.0)
        await _put(mapp, owner, "Plays some chess", 0.97, basis="inferred")
    call = FakeCall(RuntimeError("boom"), _verdicts((1, "same")))
    now = datetime.now(UTC)
    await upkeep.run(mapp, now, caller_factory=_factory(call))
    ats = sorted([await _upkept_at(mapp, o) for o in (first, second)], key=lambda x: x is None)
    assert ats == [now, None]


async def test_run_uses_memory_token_and_revokes_it(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Likes jazz", 1.0, valid_from=datetime.now(UTC) - timedelta(days=3))
    await _put(mapp, owner, "Dislikes jazz", 0.9)
    seen: list[str] = []
    call = FakeCall(_verdicts((1, "conflict")))
    now = datetime.now(UTC)
    await upkeep.run(mapp, now, caller_factory=_factory(call, seen))
    assert len(seen) == 1 and len(call.calls) == 1
    async with mapp.state.sessionmaker() as s:
        tokens = list(await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner)))
        waiting = await s.scalar(
            select(func.count())
            .select_from(Memory)
            .where(Memory.owner_id == owner, Memory.status == "waiting")
        )
    assert [t.purpose for t in tokens] == ["memory"]
    assert tokens[0].revoked_at is not None
    assert waiting == 1
    assert await _upkept_at(mapp, owner) == now


async def test_run_revokes_token_when_model_fails(mapp) -> None:
    owner = await _user(mapp)
    await _put(mapp, owner, "Likes rain", 1.0)
    await _put(mapp, owner, "Likes the rain", 0.97)
    await upkeep.run(mapp, datetime.now(UTC), caller_factory=_factory(FakeCall(ModelError())))
    async with mapp.state.sessionmaker() as s:
        tokens = list(await s.scalars(select(ModelToken).where(ModelToken.owner_id == owner)))
    assert len(tokens) == 1 and tokens[0].revoked_at is not None


def test_tick_is_registered_daily() -> None:
    from zerolag.assistant import runtime as jobs
    from zerolag.memory import tick  # noqa: F401  (registers the ticks)

    assert jobs._TICKS["memory_upkeep"][0] == "41 4 * * *"
