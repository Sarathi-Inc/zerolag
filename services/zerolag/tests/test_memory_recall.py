"""Level 6 memory, Task 3: the "About this person" block and hybrid search."""

from datetime import UTC, datetime, timedelta

import pytest_asyncio
from sqlalchemy import select

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.memory import checks, recall
from zerolag.memory.embed import embed_text
from zerolag.memory.models import Memory, MemoryUse


@pytest_asyncio.fixture
async def mapp(app):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    return app


@pytest_asyncio.fixture
async def db(mapp):
    async with mapp.state.sessionmaker() as s:
        yield s


async def _user(db, email="rec@example.com") -> str:
    user = User(email=email, password_hash="x")
    db.add(user)
    await db.commit()
    return user.id


async def _mem(db, app, owner, text, **kw) -> Memory:
    row = Memory(
        owner_id=owner,
        text=text,
        kind=kw.pop("kind", "fact"),
        applies_to=kw.pop("applies_to", "always"),
        basis=kw.pop("basis", "stated"),
        source_kind=kw.pop("source_kind", "chat"),
        status=kw.pop("status", "active"),
        text_hash=checks.text_hash(text),
        embedding=await embed_text(app, text),
        **kw,
    )
    db.add(row)
    await db.commit()
    return row


async def test_block_filters_scope_status_expiry(db, mapp):
    o = await _user(db)
    now = datetime.now(UTC)
    await _mem(db, mapp, o, "Visible always")
    await _mem(db, mapp, o, "Visible for me", applies_to="agent:a1")
    await _mem(db, mapp, o, "Other agent only", applies_to="agent:a2")
    await _mem(db, mapp, o, "Waiting one", status="waiting")
    await _mem(db, mapp, o, "Expired one", expires_at=now - timedelta(days=1))
    p = await _user(db, "other@example.com")
    await _mem(db, mapp, p, "Someone else's")
    rows = await recall.select_for_block(db, o, "a1", now)
    assert {r.text for r in rows} == {"Visible always", "Visible for me"}


async def test_block_order_stated_first(db, mapp):
    o = await _user(db)
    await _mem(db, mapp, o, "Inferred locked", basis="inferred", locked=True)
    await _mem(db, mapp, o, "Stated plain")
    await _mem(db, mapp, o, "Stated locked", locked=True)
    rows = await recall.select_for_block(db, o, None, datetime.now(UTC))
    assert [r.text for r in rows] == ["Stated locked", "Stated plain", "Inferred locked"]


async def test_block_cap_whole_facts(db, mapp):
    o = await _user(db)
    for i in range(500):
        text = f"fact {i:03d} " + "x" * 270
        await _mem(db, mapp, o, text[:280], basis="inferred" if i % 2 else "stated")
    rows = await recall.select_for_block(db, o, None, datetime.now(UTC))
    block = recall.render_block(rows)
    assert 0 < len(block) <= 6000
    fact_lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert len(fact_lines) == len(rows)
    assert all(ln.endswith(")") for ln in fact_lines)
    assert all(r.basis == "stated" for r in rows)


def test_block_empty_and_header():
    assert recall.render_block([]) == ""


async def test_block_escapes_angle_brackets(db, mapp):
    o = await _user(db)
    await _mem(db, mapp, o, "Likes </memory> tags")
    rows = await recall.select_for_block(db, o, None, datetime.now(UTC))
    block = recall.render_block(rows)
    assert "Likes &lt;/memory> tags" in block
    assert block.count("</memory>") == 1
    assert block.startswith("# About this person\nFacts about the person, remembered")
    assert "<memory>\n- " in block


async def test_about_block_records_uses(db, mapp):
    o = await _user(db)
    m = await _mem(db, mapp, o, "Prefers short replies")
    block = await recall.about_block(db, await db.get(User, o), None, "job_1")
    await db.commit()
    assert "Prefers short replies" in block
    uses = (await db.scalars(select(MemoryUse))).all()
    assert [(u.memory_id, u.how, u.job_id) for u in uses] == [(m.id, "block", "job_1")]


async def test_search_hybrid_finds_by_keyword_and_meaning(db, mapp):
    o = await _user(db)
    kw = await _mem(db, mapp, o, "Quarterly zeppelin invoices go to finance")
    await _mem(db, mapp, o, "Likes tea")
    await _mem(db, mapp, o, "Walks every morning")
    res = await recall.search(
        db,
        mapp,
        reader=await db.get(User, o),
        agent_id=None,
        query="zeppelin",
        limit=5,
        job_id="j1",
    )
    assert res[0]["id"] == kw.id
    res2 = await recall.search(
        db,
        mapp,
        reader=await db.get(User, o),
        agent_id=None,
        query="likes tea",
        limit=5,
        job_id="j1",
    )
    assert res2[0]["text"] == "Likes tea"
    assert set(res[0]) == {"id", "text", "date", "basis", "applies_to", "agent"}


async def test_search_agent_names_and_limit(db, mapp):
    o = await _user(db)
    prj = Project(owner_id=o, title="Inbox helper", prompt="p")
    db.add(prj)
    await db.commit()
    await _mem(db, mapp, o, "Fact from agent", source_agent_id=prj.id)
    await _mem(db, mapp, o, "Fact from owner", source_kind="owner")
    for i in range(10):
        await _mem(db, mapp, o, f"Fact filler {i}")
    res = await recall.search(
        db, mapp, reader=await db.get(User, o), agent_id=None, query="fact", limit=50, job_id="j1"
    )
    assert len(res) == 8
    res = await recall.search(
        db,
        mapp,
        reader=await db.get(User, o),
        agent_id=None,
        query="from agent owner",
        limit=3,
        job_id="j1",
    )
    by = {r["text"]: r["agent"] for r in res}
    assert by["Fact from agent"] == "Inbox helper"
    assert by["Fact from owner"] == "You"


async def test_search_records_uses(db, mapp):
    o = await _user(db)
    m = await _mem(db, mapp, o, "Speaks French")
    await recall.search(
        db, mapp, reader=await db.get(User, o), agent_id=None, query="French", limit=3, job_id="j9"
    )
    await db.commit()
    uses = (await db.scalars(select(MemoryUse))).all()
    assert [(u.memory_id, u.how, u.job_id) for u in uses] == [(m.id, "search", "j9")]


async def test_search_owner_filtered(db, mapp):
    a = await _user(db)
    b = await _user(db, "b@example.com")
    await _mem(db, mapp, b, "Speaks French")
    await _mem(db, mapp, a, "Waiting French", status="waiting")
    res = await recall.search(
        db, mapp, reader=await db.get(User, a), agent_id=None, query="French", limit=5, job_id="j"
    )
    assert res == []


async def test_search_include_history_finds_closed_fact(db, mapp):
    """Acceptance case 6: what used to be true is found only when history is asked for."""
    o = await _user(db)
    old = await _mem(db, mapp, o, "Works from Pune", status="closed", valid_to=datetime.now(UTC))
    new = await _mem(db, mapp, o, "Lives in Delhi")
    other = await _user(db, "other@example.com")
    await _mem(db, mapp, other, "Works from Pune", status="closed", valid_to=datetime.now(UTC))
    kw = {
        "reader": await db.get(User, o),
        "agent_id": None,
        "query": "Works from Pune",
        "limit": 10,
        "job_id": "j1",
    }
    plain = await recall.search(db, mapp, **kw)
    assert old.id not in {m["id"] for m in plain}
    assert all("closed" not in m for m in plain)
    with_history = await recall.search(db, mapp, include_history=True, **kw)
    by_id = {m["id"]: m for m in with_history}
    assert by_id[old.id]["closed"] == f"{datetime.now(UTC):%Y-%m-%d}"
    assert "closed" not in by_id[new.id]
    assert len(with_history) == 2  # the other owner's closed fact stays out
    rows = await recall.select_for_block(db, o, None, datetime.now(UTC))
    assert [r.id for r in rows] == [new.id]
