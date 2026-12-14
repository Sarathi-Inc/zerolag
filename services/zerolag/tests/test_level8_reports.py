"""Level 8 plan 3, Task 8: what Studio reads about improving by itself: the proposal's ask
reason, today's automatic improvements, and Home's reports (a release with Undo)."""

from datetime import UTC, datetime, timedelta

from test_improve_run import _key  # noqa: F401  (fixture)
from test_level8_decide import _proposal, _row

from zerolag.autonomy import decide, notices
from zerolag.autonomy import store as autonomy_store
from zerolag.builder.models import Project


async def test_a_waiting_proposal_says_why_it_asks(app, monkeypatch):
    c, _oid, pid, _v2, iid = await _proposal(app, monkeypatch, standing="suggest")
    r = await c.get(f"/api/projects/{pid}/improvements/latest")
    imp = r.json()["improvement"]
    assert imp["id"] == iid
    assert (imp["askReason"], imp["releasedBy"]) == (decide.AT_SUGGEST, None)
    await c.aclose()


async def test_autonomy_counts_todays_automatic_improvements(app, monkeypatch):
    c, oid, pid, _v2, _iid = await _proposal(app, monkeypatch, standing="suggest")
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["automaticToday"] == 0
    async with app.state.sessionmaker() as s:
        row = await autonomy_store.ensure_row(s, pid, oid)
        row.auto_day, row.auto_started = datetime.now(UTC).date(), 1
        await s.commit()
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["automaticToday"] == 1
    async with app.state.sessionmaker() as s:
        row = await autonomy_store.ensure_row(s, pid, oid)
        row.auto_day = datetime.now(UTC).date() - timedelta(days=1)
        await s.commit()
    assert (await c.get(f"/api/projects/{pid}/autonomy")).json()["automaticToday"] == 0
    await c.aclose()


async def test_home_reports_a_release_with_undo_and_a_promotion(app, monkeypatch):
    from zerolag.autonomy import loop

    monkeypatch.setattr(loop, "in_use", lambda app_: True)  # releasing by itself needs DBOS
    monkeypatch.setattr(decide, "ready_to_release", lambda card: True)
    c, oid, pid, v2, iid = await _proposal(app, monkeypatch)
    row = await _row(app, iid)
    assert (row.status, row.released_by) == ("approved", "agent")
    async with app.state.sessionmaker() as s:
        await notices.add(s, oid, pid, "promoted", "Refund now releases", "B", False)
        await notices.add(s, oid, pid, "needs_you", "Refund has a change", "R", True)
        await s.commit()
    body = (await c.get("/api/home")).json()
    needs = [n["notice_kind"] for n in body["needs"] if n["kind"] == "notice"]
    assert needs == ["needs_you"]  # a release is a report, not something to do
    feed = {f["notice_kind"]: f for f in body["feed"] if f["kind"] == "notice"}
    assert set(feed) == {"released", "promoted"}
    assert feed["released"]["undo_to"] == v2.number
    assert feed["released"]["title"] == f"Refund released v{v2.number + 1} by itself"
    assert feed["promoted"]["undo_to"] is None
    # once the agent moved on from that version, there is nothing to undo there
    async with app.state.sessionmaker() as s:
        (await s.get(Project, pid)).current_version_id = v2.id
        await s.commit()
    body = (await c.get("/api/home")).json()
    (released,) = [f for f in body["feed"] if f.get("notice_kind") == "released"]
    assert released["undo_to"] is None
    await c.aclose()
