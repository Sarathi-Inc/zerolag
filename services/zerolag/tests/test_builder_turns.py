"""Plan 2 (build from your AI tool), Task 1: builder turns in the background, started by a
personal token; the Studio keeps its in-request turn and the two never overlap."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import DECLINE, QUESTION, Script, _msg, prd_input, text, tool
from test_outside_keys import _signed_in, _user_id

from zerolag.assistant import runtime as jobs
from zerolag.builder import loop, turns
from zerolag.builder.models import BuilderTurn, PrdVersion, Project
from zerolag.config import Settings
from zerolag.generate.build import build_running, start_build
from zerolag.outside import tokens
from zerolag.outside.keys import OutsideRefused
from zerolag.proxy.tokens import ModelToken

BUSY = "The builder is busy with this agent."
TOO_MANY = "This token has used its 10 builder turns this hour. Try again later."
STOPPED = "The builder stopped before it finished. Send the message again."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


async def _owner_project(app, email: str = "owner@example.com") -> tuple[str, str]:
    """A signed-up owner (so the Studio can be used as them) and a new project of theirs."""
    async with app.state.sessionmaker() as db:
        from zerolag.accounts.models import User

        user = User(email=email, password_hash="x")
        db.add(user)
        await db.flush()
        p = Project(owner_id=user.id, title="FAQ", prompt="An FAQ bot", status="conversing")
        db.add(p)
        await db.commit()
        return user.id, p.id


async def _project_for(app, owner_id: str) -> str:
    async with app.state.sessionmaker() as db:
        p = Project(owner_id=owner_id, title="FAQ", prompt="An FAQ bot", status="conversing")
        db.add(p)
        await db.commit()
        return p.id


async def _token(app, owner_id: str, name: str = "Claude Code"):
    async with app.state.sessionmaker() as db:
        token, _ = await tokens.create(
            db,
            owner_id,
            name=name,
            permissions=["use"],
            all_agents=True,
            project_ids=[],
            daily_cap_usd=Decimal("10.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    return token


async def _start(app, pid: str, message: str, token, idem: str | None = None) -> BuilderTurn:
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        return await turns.start(app, db, project, message, token, idem)


async def _until(app, turn_id: str, *statuses: str) -> BuilderTurn:
    for _ in range(500):
        async with app.state.sessionmaker() as db:
            turn = await db.get(BuilderTurn, turn_id)
        if turn is not None and turn.status in statuses:
            return turn
        await asyncio.sleep(0.01)
    raise AssertionError(f"turn {turn_id} never reached {statuses}")


async def _view(app, turn: BuilderTurn) -> dict:
    async with app.state.sessionmaker() as db:
        return await turns.view(db, turn)


async def _row(app, **fields) -> BuilderTurn:
    async with app.state.sessionmaker() as db:
        row = BuilderTurn(
            input_json=jobs.seal({"text": "x"}, app.state.settings), messages_before=0, **fields
        )
        db.add(row)
        await db.commit()
        return row


async def test_turn_runs_in_background_and_reports(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    Script(upstream_mock, _msg([text("Thanks!"), tool("ask_question", QUESTION)]))
    turn = await _start(app, pid, "An FAQ bot for my cafe", token)
    assert turn.status == "queued" and turn.token_id == token.id and turn.owner_id == owner
    assert turn.messages_before == 0 and turn.plan_before is None
    done = await _until(app, turn.id, "done", "failed")
    assert done.status == "done" and done.error is None
    assert done.started_at is not None and done.ended_at is not None
    view = await _view(app, done)
    assert view["id"] == turn.id and view["status"] == "done"
    assert view["reply"] == ["Thanks!"]
    assert view["question"] == {
        "text": "Who will use it?",
        "options": QUESTION["options"],
        "allow_other": True,
    }
    assert view["plan_version"] is None and view["declined"] is False and view["error"] is None

    Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
    turn = await _start(app, pid, "Customers", token)
    assert turn.messages_before == 3 and turn.plan_before is None
    done = await _until(app, turn.id, "done", "failed")
    view = await _view(app, done)
    assert view["plan_version"] == 1 and view["question"] is None
    assert view["reply"] == [loop.PLAN_MESSAGE]
    async with app.state.sessionmaker() as db:
        stored = await db.get(BuilderTurn, turn.id)
        assert stored.input_json != "Customers"  # sealed
        assert jobs.unseal(stored.input_json, app.state.settings) == {"text": "Customers"}


async def test_decline_is_reported(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    Script(upstream_mock, _msg([tool("decline_out_of_scope", DECLINE)]))
    turn = await _start(app, pid, "Something big", token)
    view = await _view(app, await _until(app, turn.id, "done", "failed"))
    assert view["declined"] is True
    assert view["reply"][0].startswith("I can't build that yet.")


async def test_studio_and_token_turns_never_overlap(app, upstream_mock):
    c = await _signed_in(app, "studio@example.com")
    owner = await _user_id(app, "studio@example.com")
    pid = await _project_for(app, owner)
    token = await _token(app, owner)

    # A Studio turn holds the project's lock: a token's turn is refused.
    lock = loop._locks.setdefault(pid, asyncio.Lock())
    await lock.acquire()
    try:
        with pytest.raises(OutsideRefused) as e:
            await _start(app, pid, "An FAQ bot", token)
        assert (e.value.status, e.value.sentence) == (409, BUSY)
    finally:
        lock.release()
        loop._locks.pop(pid, None)

    # A token's turn is running: the Studio's message is refused.
    gate = asyncio.Event()
    calls: list[httpx.Request] = []

    async def slow(request):
        calls.append(request)
        await gate.wait()
        return httpx.Response(200, json=_msg([tool("ask_question", QUESTION)]))

    upstream_mock.client._transport = httpx.MockTransport(slow)
    turn = await _start(app, pid, "An FAQ bot", token)
    for _ in range(300):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls
    r = await c.post(f"/api/projects/{pid}/messages", json={"text": "Hello"})
    assert r.status_code == 409 and r.json()["detail"] == BUSY
    # and a second token turn of the same project too
    with pytest.raises(OutsideRefused) as e:
        await _start(app, pid, "Again", token)
    assert (e.value.status, e.value.sentence) == (409, BUSY)
    gate.set()
    await _until(app, turn.id, "done")

    # A queued token turn (not yet holding the lock) refuses the Studio too.
    queued = await _row(app, project_id=pid, owner_id=owner, token_id=token.id, status="queued")
    r = await c.post(f"/api/projects/{pid}/messages", json={"text": "Hello"})
    assert r.status_code == 409 and r.json()["detail"] == BUSY
    async with app.state.sessionmaker() as db:
        await db.delete(await db.get(BuilderTurn, queued.id))
        await db.commit()
    await c.aclose()


async def test_build_running_refuses_a_turn(app, upstream_mock, monkeypatch):
    from zerolag.generate import build

    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    monkeypatch.setattr(build, "_running", {pid})
    with pytest.raises(OutsideRefused) as e:
        await _start(app, pid, "An FAQ bot", token)
    assert (e.value.status, e.value.sentence) == (409, BUSY)


async def test_restart_fails_running_turn(app, upstream_mock):
    owner, pid = await _owner_project(app)
    other = await _project_for(app, owner)
    token = await _token(app, owner)
    running = await _row(
        app,
        project_id=pid,
        owner_id=owner,
        token_id=token.id,
        status="running",
        started_at=datetime.now(UTC),
    )
    queued = await _row(app, project_id=other, owner_id=owner, token_id=token.id, status="queued")
    await turns.recover(app)
    for t in (running, queued):
        async with app.state.sessionmaker() as db:
            row = await db.get(BuilderTurn, t.id)
        assert row.status == "failed" and row.error == STOPPED and row.ended_at is not None

    # The minute sweep: a turn running over 30 minutes fails; a recent one keeps running.
    now = datetime.now(UTC)
    old = await _row(
        app,
        project_id=pid,
        owner_id=owner,
        token_id=token.id,
        status="running",
        started_at=now - timedelta(minutes=31),
    )
    fresh = await _row(
        app,
        project_id=other,
        owner_id=owner,
        token_id=token.id,
        status="running",
        started_at=now - timedelta(minutes=5),
    )
    await turns.sweep(app, now)
    async with app.state.sessionmaker() as db:
        assert (await db.get(BuilderTurn, old.id)).status == "failed"
        assert (await db.get(BuilderTurn, old.id)).error == STOPPED
        assert (await db.get(BuilderTurn, fresh.id)).status == "running"


async def test_turns_per_hour(app, upstream_mock):
    owner, pid = await _owner_project(app)
    other = await _project_for(app, owner)
    token = await _token(app, owner)
    second = await _token(app, owner, name="Cursor")
    assert turns.TURNS_PER_HOUR == 10
    for _ in range(10):
        await _row(app, project_id=other, owner_id=owner, token_id=token.id, status="done")
    with pytest.raises(OutsideRefused) as e:
        await _start(app, pid, "An FAQ bot", token)
    assert (e.value.status, e.value.sentence) == (429, TOO_MANY)
    # Turns over an hour old don't count, and the limit is per token.
    async with app.state.sessionmaker() as db:
        rows = (await db.scalars(select(BuilderTurn))).all()
        for r in rows[:1]:
            r.created_at = datetime.now(UTC) - timedelta(hours=2)
        await db.commit()
    Script(upstream_mock, _msg([text("ok")], "end_turn"), _msg([text("ok")], "end_turn"))
    turn = await _start(app, pid, "An FAQ bot", token)
    await _until(app, turn.id, "done")
    turn = await _start(app, pid, "More", second)
    await _until(app, turn.id, "done")


async def test_idempotency_returns_same_turn(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    second = await _token(app, owner, name="Cursor")
    Script(upstream_mock, _msg([text("ok")], "end_turn"), _msg([text("ok")], "end_turn"))
    first = await _start(app, pid, "An FAQ bot", token, "key-1")
    again = await _start(app, pid, "An FAQ bot", token, "key-1")
    assert again.id == first.id
    await _until(app, first.id, "done")
    again = await _start(app, pid, "An FAQ bot", token, "key-1")
    assert again.id == first.id
    async with app.state.sessionmaker() as db:
        assert len((await db.scalars(select(BuilderTurn))).all()) == 1
    # The key is per token.
    other = await _start(app, pid, "An FAQ bot", second, "key-1")
    assert other.id != first.id
    await _until(app, other.id, "done")
    # After 24 hours the key is free again.
    async with app.state.sessionmaker() as db:
        row = await db.get(BuilderTurn, first.id)
        row.created_at = datetime.now(UTC) - timedelta(hours=25)
        await db.commit()
    newer = await _start(app, pid, "Again", token, "key-1")
    assert newer.id != first.id
    await _until(app, newer.id, "done")


async def test_turn_spend_counts_on_token(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
    turn = await _start(app, pid, "An FAQ bot", token)
    await _until(app, turn.id, "done")
    async with app.state.sessionmaker() as db:
        (builder,) = (
            await db.scalars(select(ModelToken).where(ModelToken.purpose == "builder"))
        ).all()
    assert builder.personal_token_id == token.id

    # A build started for the token carries it on its model tokens too.
    upstream_mock.handler = lambda request: httpx.Response(
        400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
    )
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        version = await db.scalar(select(PrdVersion.version).where(PrdVersion.project_id == pid))
        await start_build(app, db, project, version, personal_token_id=token.id)
    for _ in range(500):
        if not build_running(pid):
            break
        await asyncio.sleep(0.01)
    async with app.state.sessionmaker() as db:
        made = (await db.scalars(select(ModelToken).where(ModelToken.purpose == "builder"))).all()
    assert len(made) == 2 and all(t.personal_token_id == token.id for t in made)


async def test_via_label_on_user_message(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    script = Script(upstream_mock, _msg([text("ok")], "end_turn"))
    turn = await _start(app, pid, "An FAQ bot", token)
    await _until(app, turn.id, "done")
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
    assert project.messages[0]["role"] == "user"
    assert project.messages[0]["via"] == "From outside · Claude Code"
    assert "From outside" not in str(script.bodies[0]["messages"])
    assert "From outside" not in str(script.bodies[0]["system"])
    # A Studio turn carries no via.
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        project = await loop.run_turn(app, db, project, "Thanks")
    assert "via" not in project.messages[-2]


async def test_busy_race_maps_to_busy_sentence(app, upstream_mock, monkeypatch):
    """A Studio turn that wins the window between the row's commit and the lock."""
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)

    async def busy(*a, **k):
        raise loop.BusyError()

    monkeypatch.setattr(turns, "run_turn", busy)
    turn = await _start(app, pid, "An FAQ bot", token)
    done = await _until(app, turn.id, "failed")
    assert done.error == BUSY
    assert (await _view(app, done))["reply"] == []


async def test_view_never_shows_another_turns_reply(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        project.messages = [
            {"role": "user", "text": "From Studio"},
            {"role": "assistant", "text": "Studio's answer"},
        ]
        await db.commit()
    row = await _row(
        app,
        project_id=pid,
        owner_id=owner,
        token_id=token.id,
        status="failed",
        started_at=datetime.now(UTC),
    )
    assert (await _view(app, row))["reply"] == []  # the message there isn't this turn's
    async with app.state.sessionmaker() as db:
        project = await db.get(Project, pid)
        project.messages = [
            {"role": "user", "text": "x", "via": "From outside · Claude Code"},
            {"role": "assistant", "text": "Mine"},
        ]
        await db.commit()
    assert (await _view(app, row))["reply"] == ["Mine"]
    never = await _row(
        app, project_id=pid, owner_id=owner, token_id=token.id, status="failed", error=BUSY
    )
    assert (await _view(app, never))["reply"] == []  # it never ran


async def test_concurrent_duplicate_key_gets_same_turn(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    Script(upstream_mock, _msg([text("ok")], "end_turn"))
    results = await asyncio.gather(
        *[_start(app, pid, "An FAQ bot", token, "same") for _ in range(3)],
        return_exceptions=True,
    )
    assert not [r for r in results if isinstance(r, Exception)], results
    assert len({r.id for r in results}) == 1
    await _until(app, results[0].id, "done")


async def test_builder_error_and_limit_sentences_fail_the_turn(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner)
    upstream_mock.handler = lambda request: httpx.Response(
        400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
    )
    turn = await _start(app, pid, "An FAQ bot", token)
    done = await _until(app, turn.id, "failed")
    assert done.error == loop.ERROR_MESSAGE
    assert (await _view(app, done))["error"] == loop.ERROR_MESSAGE

    from zerolag.proxy.limits import LIMIT_PREFIXES

    limit = LIMIT_PREFIXES[0] + "5.00. Try again later."
    assert turns._failure([{"role": "assistant", "text": loop.GAVE_UP_MESSAGE}]) == (
        loop.GAVE_UP_MESSAGE
    )
    assert turns._failure([{"role": "assistant", "text": limit}]) == limit
    assert turns._failure([{"role": "assistant", "text": "Thanks!"}]) is None


async def test_refusal_leaves_callers_objects_loaded(app, upstream_mock):
    owner, pid = await _owner_project(app)
    token = await _token(app, owner, name="Cursor")
    lock = loop._locks.setdefault(pid, asyncio.Lock())
    await lock.acquire()
    try:
        async with app.state.sessionmaker() as db:
            project = await db.get(Project, pid)
            tok = await db.get(type(token), token.id)
            with pytest.raises(OutsideRefused):
                await turns.start(app, db, project, "x", tok, None)
            assert (project.id, tok.name) == (pid, "Cursor")  # no lazy load needed
    finally:
        lock.release()
        loop._locks.pop(pid, None)
