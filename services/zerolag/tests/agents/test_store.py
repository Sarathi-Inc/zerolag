"""The scoped store: runs, conversations and users, kept apart by project, env and session."""

import uuid

import pytest
from sqlalchemy import func, select

from zerolag.accounts.models import User
from zerolag.agents.models import NativeFeedback, NativeMemory
from zerolag.agents.scope import AgentScope, is_native, parse
from zerolag.agents.store import ALL_USERS, ConversationNotFound, Store, delete_scope, run_dict
from zerolag.agents.version import RUNTIME_VERSION
from zerolag.builder.models import Project


async def _project(app) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email="o@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id


async def _add(store: Store, n: int, user_id: str | None = None, conv: str | None = None) -> list:
    return [
        await store.record(
            model="m",
            input=f"in{i}",
            output=f"out{i}",
            input_tokens=1,
            output_tokens=2,
            error=None,
            conversation_id=conv,
            user_id=user_id,
            latency_ms=5,
        )
        for i in range(n)
    ]


def test_scope_name_round_trip() -> None:
    scope = AgentScope("p1", "preview", "s1")
    assert scope.name() == "native/p1/preview/s1"
    assert parse(scope.name()) == scope
    assert AgentScope("p1", "deployed").name() == "native/p1/deployed/"
    assert parse("native/p1/deployed/") == AgentScope("p1", "deployed", "")
    assert parse("agent-x") is None and parse("native/p1/bogus/") is None
    assert is_native("native/p1/deployed/") and not is_native("agent-x") and not is_native(None)


async def test_runs_paged_by_seq(app) -> None:
    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), "b1")
    runs = await _add(store, 5)
    page, cursor = await store.page(2, None, None)
    assert [r.id for r in page] == [runs[4].id, runs[3].id] and cursor == runs[3].seq
    page, cursor = await store.page(2, cursor, None)
    assert [r.id for r in page] == [runs[2].id, runs[1].id]
    page, cursor = await store.page(2, cursor, None)
    assert [r.id for r in page] == [runs[0].id] and cursor is None
    page, _ = await store.page(500, None, None)
    assert len(page) == 5


async def test_users_kept_apart(app) -> None:
    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), None)
    [a] = await _add(store, 1, "alice")
    [anon] = await _add(store, 1, None)
    assert (await store.get(a.id, "alice")).id == a.id
    assert await store.get(a.id, "bob") is None
    assert await store.get(a.id, None) is None
    assert await store.get(anon.id, "alice") is None
    assert (await store.get(anon.id, None)).id == anon.id
    assert [r.id for r in (await store.page(10, None, "alice"))[0]] == [a.id]
    assert [r.id for r in (await store.page(10, None, None))[0]] == [anon.id]


async def test_all_users_lists_everyone(app) -> None:
    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), None)
    [a] = await _add(store, 1, "alice")
    [anon] = await _add(store, 1, None)
    assert {r.id for r in (await store.page(10, None, ALL_USERS))[0]} == {a.id, anon.id}
    assert (await store.get(a.id, ALL_USERS)).id == a.id


async def test_preview_rows_never_in_deployed(app) -> None:
    pid = await _project(app)
    deployed = Store(app.state.sessionmaker, AgentScope(pid, "deployed"), None)
    preview = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s1"), None)
    check = Store(app.state.sessionmaker, AgentScope(pid, "check", "s1"), None)
    [d] = await _add(deployed, 1)
    [p] = await _add(preview, 1)
    [c] = await _add(check, 1)
    assert [r.id for r in (await deployed.page(10, None, ALL_USERS))[0]] == [d.id]
    assert await deployed.get(p.id, ALL_USERS) is None
    assert await deployed.get(c.id, ALL_USERS) is None
    assert [r.id for r in (await preview.page(10, None, ALL_USERS))[0]] == [p.id]
    other = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s2"), None)
    assert (await other.page(10, None, ALL_USERS))[0] == []


async def test_conversations_and_history(app) -> None:
    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), None)
    conv = await store.new_conversation("alice")
    assert conv.id.startswith("conv_") and conv.user_id == "alice"
    await _add(store, 45, "alice", conv.id)
    await store.record(
        model="m",
        input="bad",
        output=None,
        input_tokens=0,
        output_tokens=0,
        error="boom",
        conversation_id=conv.id,
        user_id="alice",
        latency_ms=1,
    )
    history = await store.history(conv.id, "alice")
    assert len(history) == 80 and history[0] == {"role": "user", "content": "in5"}
    assert history[-1] == {"role": "assistant", "content": "out44"}
    with pytest.raises(ConversationNotFound):
        await store.history(conv.id, "bob")
    with pytest.raises(ConversationNotFound):
        await store.history("conv_missing", "alice")
    assert await store.conversation_for_context(conv.id, "alice") == conv.id
    with pytest.raises(ConversationNotFound):
        await store.conversation_for_context(conv.id, "bob")
    assert await store.conversation_for_context("ctx1", None) == "ctx1"
    assert await store.conversation_for_context("ctx1", None) == "ctx1"


async def test_delete_user_counts(app) -> None:
    pid = await _project(app)
    store = Store(app.state.sessionmaker, AgentScope(pid, "deployed"), None)
    preview = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s"), None)
    conv = await store.new_conversation("alice")
    await _add(store, 2, "alice", conv.id)
    await _add(store, 1, "bob")
    await _add(preview, 1, "alice")
    assert await store.delete_user("alice") == 3  # two runs and one conversation
    assert await store.delete_user("alice") == 0
    assert len((await store.page(10, None, ALL_USERS))[0]) == 1
    assert len((await preview.page(10, None, ALL_USERS))[0]) == 1


async def test_delete_scope_refuses_deployed(app) -> None:
    pid = await _project(app)
    deployed = Store(app.state.sessionmaker, AgentScope(pid, "deployed"), None)
    preview = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s1"), None)
    keep = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s2"), None)
    await _add(deployed, 1)
    conv = await preview.new_conversation(None)
    await _add(preview, 2, None, conv.id)
    await _add(keep, 1)
    with pytest.raises(ValueError):
        await delete_scope(app.state.sessionmaker, AgentScope(pid, "deployed"))
    assert len((await deployed.page(10, None, ALL_USERS))[0]) == 1
    await delete_scope(app.state.sessionmaker, AgentScope(pid, "preview", "s1"))
    assert (await preview.page(10, None, ALL_USERS))[0] == []
    assert len((await keep.page(10, None, ALL_USERS))[0]) == 1
    assert len((await deployed.page(10, None, ALL_USERS))[0]) == 1


async def _memory_and_feedback(store: Store, user_id: str | None) -> None:
    async with store.sessions() as s:
        for n in range(2):
            s.add(
                NativeMemory(
                    **store.scope_values(),
                    id=f"m{uuid.uuid4().hex[:10]}",
                    user_id=user_id or "",
                    text=f"fact {n}",
                    status="active",
                )
            )
        s.add(
            NativeFeedback(
                **store.scope_values(),
                id=f"fbk_{uuid.uuid4().hex[:12]}",
                run_id="run_x",
                user_id=user_id,
                user_key=user_id or "",
                rating="up",
            )
        )
        await s.commit()


async def _count(store: Store, model) -> int:
    async with store.sessions() as s:
        return (
            await s.execute(select(func.count()).select_from(model).where(*store._in_scope(model)))
        ).scalar_one()


async def test_delete_user_removes_memory_and_feedback(app) -> None:
    pid = await _project(app)
    store = Store(app.state.sessionmaker, AgentScope(pid, "deployed"), None)
    preview = Store(app.state.sessionmaker, AgentScope(pid, "preview", "s"), None)
    await _memory_and_feedback(store, "alice")
    await _memory_and_feedback(store, "bob")
    await _memory_and_feedback(preview, "alice")
    assert await store.delete_user("alice") == 3  # two facts and one rating
    assert await _count(store, NativeMemory) == 2 and await _count(store, NativeFeedback) == 1
    assert await _count(preview, NativeMemory) == 2 and await _count(preview, NativeFeedback) == 1


async def test_delete_scope_removes_memory_and_feedback(app) -> None:
    pid = await _project(app)
    gone = Store(app.state.sessionmaker, AgentScope(pid, "check", "s1"), None)
    keep = Store(app.state.sessionmaker, AgentScope(pid, "check", "s2"), None)
    deployed = Store(app.state.sessionmaker, AgentScope(pid, "deployed"), None)
    for store in (gone, keep, deployed):
        await _memory_and_feedback(store, "alice")
    await delete_scope(app.state.sessionmaker, gone.scope)
    assert await _count(gone, NativeMemory) == 0 and await _count(gone, NativeFeedback) == 0
    for store in (keep, deployed):
        assert await _count(store, NativeMemory) == 2
        assert await _count(store, NativeFeedback) == 1


async def test_run_records_build_and_runtime_version(app) -> None:
    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), "build-9")
    [run] = await _add(store, 1)
    assert run.build_id == "build-9" and run.runtime_version == RUNTIME_VERSION
    assert run.id.startswith("run_") and run.status == "succeeded"
    d = run_dict(run)
    assert d["input"] == "in0" and d["tool_calls"] == [] and d["conversation_id"] is None
    failed = await store.record(
        model="m", input="x", output=None, input_tokens=0, output_tokens=0,
        error="e", conversation_id=None, user_id=None, latency_ms=1,
    )  # fmt: skip
    assert failed.status == "failed"


async def test_record_logs_whether_the_reply_was_truncated(app, caplog) -> None:
    import json
    import logging

    store = Store(app.state.sessionmaker, AgentScope(await _project(app), "deployed"), "b1")
    with caplog.at_level(logging.INFO, logger="zerolag.agents.runs"):
        cut = await store.record(
            model="m",
            input="i",
            output="o",
            input_tokens=1,
            output_tokens=2,
            error=None,
            conversation_id=None,
            user_id=None,
            latency_ms=5,
            truncated=True,
        )
        (plain,) = await _add(store, 1)
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == "zerolag.agents.runs"]
    assert [(line["run.id"], line["run.truncated"]) for line in lines] == [
        (cut.id, True),
        (plain.id, False),
    ]
