"""Level 9 plan 3, Task 2: a Can ask change gives a lead one Core test with a wrong member
answer (once), under the pool writer's guards."""

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from test_handoffs_members import _agent, _employee, _signup

from zerolag.autonomy import pools
from zerolag.autonomy import store as autonomy_store
from zerolag.config import Settings
from zerolag.handoffs import members
from zerolag.versions import cases as saved
from zerolag.versions import runs

WRONG_ANSWER_CASE = {
    "input": "Summarise this week's leads.",
    "checks": [{"kind": "judge", "rubric": "Sends the member's wrong count back."}],
    "recorded": [
        {
            "tool": "ask_a_name",
            "input": {"request": "Count the leads."},
            "result": {"ok": True, "from": "A name", "answer": "There were -3 leads."},
        }
    ],
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "pools_on_plan": True,
        }
    )


@pytest.fixture
def writes(monkeypatch) -> list[dict]:
    """The pool writer, faked: one wrong-answer case; every case is proven."""
    calls: list[dict] = []

    async def write(app, project_id, owner_id, plan, pool, n, avoid, ask=None):
        calls.append({"project_id": project_id, "pool": pool, "n": n, "ask": ask})
        return [dict(WRONG_ANSWER_CASE)]

    async def prove(app, project_id, owner_id, cases):
        return list(cases), 0

    monkeypatch.setattr(pools, "write_pool_cases", write)
    monkeypatch.setattr(pools, "_prove", prove)
    return calls


async def _lead(app):
    c, owner = await _signup(app, "lead@example.com")
    async with app.state.sessionmaker() as db:
        lead = await _employee(db, owner, "Lead")
        a = await _agent(db, owner, "chat", "running", "A")
        b = await _agent(db, owner, "chat", "running", "B")
        await db.commit()
    return c, owner, lead, a, b


async def _core(app, project_id: str) -> list[dict]:
    async with app.state.sessionmaker() as db:
        rows = await saved.list_rows(db, project_id)
        return [saved.open_case(r, app.state.settings) for r in rows if r.pool == "core"]


async def _put(c, lead: str, ids: list[str]) -> None:
    r = await c.put(f"/api/employees/{lead}/can-ask", json={"member_ids": ids})
    assert r.status_code == 200, r.text
    await pools.wait_idle()


PLAIN_CORE = {
    "input": "What's on my calendar today?",
    "checks": [{"kind": "judge", "rubric": "Lists today's meetings."}],
}


async def _with_core(app, owner_id: str, lead: str) -> None:
    """A Core test that asks nobody (its pools were written before it led anyone)."""
    from zerolag.builder.models import Project
    from zerolag.versions import store as versions_store

    async with app.state.sessionmaker() as db:
        project = await db.get(Project, lead)
        await versions_store.add_saved_case(
            db, app.state.settings, project, owner_id, "generated", PLAIN_CORE, None, "core"
        )
        await db.commit()


async def test_can_ask_change_tops_up_once(app, writes):
    c, owner, lead, a, b = await _lead(app)
    await _with_core(app, owner.id, lead)
    try:
        await _put(c, lead, [a])
        assert writes == [{"project_id": lead, "pool": "core", "n": 1, "ask": pools.HANDOFF_ASK}]
        plain, case = await _core(app, lead)
        assert pools.asks_a_member(case) and not pools.asks_a_member(plain)
        await _put(c, lead, [a, b])  # changed again: it already has a hand-off test
        assert len(writes) == 1 and len(await _core(app, lead)) == 2
    finally:
        await c.aclose()
    assert "lead to send it back" in pools.HANDOFF_ASK
    prompt = pools._prompt(
        {"template": "employee"}, "core", 1, [], [{"name": "A"}], pools.HANDOFF_ASK
    )
    assert "Write 1 Core test case where" in prompt
    assert "Include one where a person asks" not in prompt  # not the full pool's ask


async def test_no_top_up_when_list_unchanged_or_off(app, writes):
    c, owner, lead, a, b = await _lead(app)
    await _with_core(app, owner.id, lead)
    try:
        await _put(c, lead, [])  # unchanged (empty)
        async with app.state.sessionmaker() as db:
            await members.set_can_ask(db, owner.id, lead, [a])
            await db.commit()
        await _put(c, lead, [a])  # unchanged
        assert writes == []
        assert runs.reserve(lead)  # another run holds the slot
        try:
            await _put(c, lead, [b])
        finally:
            runs.release(lead)
        assert writes == []
        async with app.state.sessionmaker() as db:
            row = await autonomy_store.ensure_row(db, lead, owner.id)
            row.mode = "off"
            await db.commit()
        await _put(c, lead, [a])  # self-improvement off
        assert writes == []
        async with app.state.sessionmaker() as db:
            row = await autonomy_store.ensure_row(db, lead, owner.id)
            row.mode = "earned"
            await db.commit()
        await _put(c, lead, [])  # nobody to ask
        assert writes == [] and len(await _core(app, lead)) == 1
    finally:
        await c.aclose()


async def test_no_core_tests_writes_full_pools(app, writes, monkeypatch):
    """A lead with no saved tests gets its full pools written, not one hand-off case."""
    full: list[str] = []

    async def generate(app_, project_id, owner_id):
        full.append(project_id)

    monkeypatch.setattr(pools, "generate_pools", generate)
    c, _owner, lead, a, _b = await _lead(app)
    try:
        await _put(c, lead, [a])
    finally:
        await c.aclose()
    assert full == [lead] and writes == [] and await _core(app, lead) == []
