# ruff: noqa: F811
"""The feedback inbox: list, accept, dismiss, relabel, sort again, save a preference."""

import asyncio

import pytest
from sqlalchemy import select
from test_case_runs import Judge
from test_feedback_sync import MEMORY, Agent, _deployed_project, _key, fleet  # noqa: F401
from test_generate_build import _login, _project

from zerolag.feedback import routes, sorter, store, sync
from zerolag.feedback.models import FeedbackItem
from zerolag.runtime import activity
from zerolag.versions import cases as saved
from zerolag.versions.models import SavedCase

CASE = {
    "example": 0,
    "input": "Where is my order?",
    "checks": [{"kind": "judge", "rubric": "Asks for the order number first."}],
}
FIX = {"label": "fix", "reason": "It should ask for the order number.", "case": CASE}
EDITED = {**CASE, "input": "Where is my parcel?"}


async def _add(app, pid, oid, n=1, **over):
    """One feedback item straight in the database; returns its id."""
    content = {"correction": "Short please.", "input": "i", "output": "o", "history": [],
               "userId": "u1"}  # fmt: skip
    over_content = over.pop("content", {})
    draft = over.pop("draft", None)
    fields = {
        "project_id": pid, "owner_id": oid, "source": "caller", "agent_feedback_id": f"fbk_{n}",
        "run_id": f"r{n}", "rating": "down",
        "content_ciphertext": store.seal_content({**content, **over_content}, app.state.settings),
    }  # fmt: skip
    if draft is not None:
        fields["draft_ciphertext"] = store.seal_content(draft, app.state.settings)
    fields.update(over)
    async with app.state.sessionmaker() as s:
        item = FeedbackItem(**fields)
        s.add(item)
        await s.commit()
        return item.id


async def _make_case(app, pid, oid, iid):
    """Mark an item as already turned into a saved case."""
    async with app.state.sessionmaker() as s:
        row = SavedCase(project_id=pid, owner_id=oid, source="feedback", case_hash="h",
                        case_ciphertext="x")  # fmt: skip
        s.add(row)
        await s.flush()
        (await s.get(FeedbackItem, iid)).case_id = row.id
        await s.commit()


async def _get(app, iid) -> FeedbackItem:
    async with app.state.sessionmaker() as s:
        return await s.get(FeedbackItem, iid)


def _url(pid, iid="", action=""):
    return f"/api/projects/{pid}/feedback" + (f"/{iid}/{action}" if iid else "")


async def _setup(app, fleet):
    c, oid = await _login(app)
    pid, agent = await _deployed_project(app, oid, fleet, memory=MEMORY)
    return c, oid, pid, agent


async def test_list_filters_counts_and_pages(app, fleet, monkeypatch):
    c, oid, pid, _agent = await _setup(app, fleet)
    a = await _add(app, pid, oid, 1, label="fix", status="case_waiting", draft=CASE)
    b = await _add(app, pid, oid, 2, label="preference", status="preference")
    d = await _add(app, pid, oid, 3)
    r = await c.get(_url(pid))
    body = r.json()
    assert [i["id"] for i in body["items"]] == [d, b, a]  # newest first
    assert body["counts"] == {
        "received": 1, "case_waiting": 1, "case_added": 0, "preference": 1, "duplicate": 0,
        "dismissed": 0, "proposed": 0, "live": 0, "reverted": 0,
    }  # fmt: skip
    assert body["nextCursor"] is None
    assert body["items"][2]["draft"] == CASE and body["items"][2]["correction"] == "Short please."
    only = (await c.get(_url(pid) + "?status=case_waiting")).json()
    assert [i["id"] for i in only["items"]] == [a] and only["counts"]["preference"] == 1
    lab = (await c.get(_url(pid) + "?label=preference")).json()
    assert [i["id"] for i in lab["items"]] == [b]
    assert (await c.get(_url(pid) + "?status=nope")).status_code == 422
    monkeypatch.setattr(routes, "PAGE_MAX", 2)
    first = (await c.get(_url(pid))).json()
    assert [i["id"] for i in first["items"]] == [d, b] and first["nextCursor"]
    second = (await c.get(_url(pid), params={"cursor": first["nextCursor"]})).json()
    assert [i["id"] for i in second["items"]] == [a] and second["nextCursor"] is None
    assert (await c.get(_url(pid), params={"cursor": "junk"})).status_code == 422


async def test_accept_with_an_edited_draft_adds_the_case_and_writes_back(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, label="fix", status="case_waiting", draft=CASE,
                     agent_feedback_id="fbk_a")  # fmt: skip
    r = await c.post(_url(pid, iid, "accept"), json={"case": EDITED})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["status"], out["draft"]["input"]) == ("case_added", "Where is my parcel?")
    assert out["caseId"]
    async with app.state.sessionmaker() as s:
        row = await s.get(SavedCase, out["caseId"])
        assert row.source == "feedback"
    assert agent.statuses["fbk_a"]["status"] == "case_added"
    assert (await _get(app, iid)).pushed_status == "case_added"


async def test_accept_uses_the_stored_draft_and_refuses_twice(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, status="case_waiting", draft=CASE)
    assert (await c.post(_url(pid, iid, "accept"), json={})).json()["status"] == "case_added"
    again = await c.post(_url(pid, iid, "accept"), json={})
    assert (again.status_code, again.json()["detail"]) == (409, routes.ALREADY_MADE)


async def test_accept_without_a_draft_is_409(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1)
    r = await c.post(_url(pid, iid, "accept"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, "This feedback has no test case to add.")
    # an edited case alone is enough: it becomes the draft
    ok = await c.post(_url(pid, iid, "accept"), json={"case": EDITED})
    assert ok.status_code == 200 and ok.json()["status"] == "case_added"


async def test_accept_rejects_an_invalid_edited_case(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, status="case_waiting", draft=CASE)
    r = await c.post(_url(pid, iid, "accept"), json={"case": {"example": 0, "input": ""}})
    assert r.status_code == 422 and r.json()["detail"]
    item = await _get(app, iid)
    assert (item.status, item.case_id) == ("case_waiting", None)
    assert store.draft_of(item, app.state.settings) == CASE  # the bad edit was not kept


async def test_accept_at_the_cap_and_duplicate_are_409(app, fleet, monkeypatch):
    c, oid, pid, _agent = await _setup(app, fleet)
    first = await _add(app, pid, oid, 1, status="case_waiting", draft=CASE)
    second = await _add(app, pid, oid, 2, status="case_waiting", draft=CASE)
    assert (await c.post(_url(pid, first, "accept"), json={})).status_code == 200
    dup = await c.post(_url(pid, second, "accept"), json={})
    assert (dup.status_code, dup.json()["detail"]) == (409, saved.DUPLICATE)
    assert (await _get(app, second)).status == "case_waiting"
    monkeypatch.setattr(saved, "MAX_SAVED_CASES", 1)
    monkeypatch.setattr(saved, "OVER_CAP", "full")
    third = await _add(app, pid, oid, 3, status="case_waiting", draft=EDITED)
    full = await c.post(_url(pid, third, "accept"), json={})
    assert (full.status_code, full.json()["detail"]) == (409, "full")


async def test_dismiss_with_a_reason_writes_back(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, agent_feedback_id="fbk_a")
    r = await c.post(_url(pid, iid, "dismiss"), json={"reason": "Not a real problem."})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["statusNote"]) == ("dismissed", "Not a real problem.")
    assert agent.statuses["fbk_a"] == {"status": "dismissed", "note": "Not a real problem."}
    assert (await c.post(_url(pid, iid, "dismiss"), json={"reason": "x" * 301})).status_code == 422
    bare = await c.post(_url(pid, iid, "dismiss"), json={})
    assert (bare.json()["status"], bare.json()["statusNote"]) == ("dismissed", None)


@pytest.mark.parametrize("status", ["proposed", "live", "reverted"])
async def test_dismiss_refused_for_feedback_in_a_version(app, fleet, status):
    c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, status=status, version_number=3)
    r = await c.post(_url(pid, iid, "dismiss"), json={})
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "This feedback is part of a version, so it can't be dismissed.",
    )
    assert (await _get(app, iid)).status == status


async def test_list_filters_by_the_version_statuses(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    made = {
        status: await _add(app, pid, oid, n, status=status, version_number=3)
        for n, status in enumerate(("proposed", "live", "reverted"), start=1)
    }
    for status, iid in made.items():
        r = await c.get(_url(pid) + f"?status={status}")
        assert r.status_code == 200, r.text
        assert [i["id"] for i in r.json()["items"]] == [iid]


async def test_relabel_to_fix_with_a_draft_waits_and_never_adds(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, label="preference", status="preference", draft=CASE,
                     agent_feedback_id="fbk_a")  # fmt: skip
    r = await c.post(_url(pid, iid, "label"), json={"label": "fix"})
    assert r.status_code == 200
    out = r.json()
    assert (out["label"], out["status"], out["caseId"]) == ("fix", "case_waiting", None)
    assert out["draft"] == CASE  # the draft is kept
    assert agent.statuses["fbk_a"]["status"] == "case_waiting"
    async with app.state.sessionmaker() as s:
        assert list(await s.scalars(select(SavedCase))) == []
    # an owner's Test-tab item too: relabel never adds
    own = await _add(app, pid, oid, 2, source="owner", origin="test", agent_feedback_id=None,
                     draft=CASE, label="preference", status="preference")  # fmt: skip
    again = await c.post(_url(pid, own, "label"), json={"label": "fix"})
    assert again.json()["status"] == "case_waiting" and again.json()["caseId"] is None


async def test_relabel_rules(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1)
    for label, status in (
        ("fix", "received"),  # no draft: nothing waits
        ("preference", "preference"),
        ("duplicate", "duplicate"),
        ("suspicious", "received"),
    ):
        r = await c.post(_url(pid, iid, "label"), json={"label": label})
        assert (r.json()["label"], r.json()["status"]) == (label, status)
    assert (await c.post(_url(pid, iid, "label"), json={"label": "unlabelled"})).status_code == 422
    done = await _add(app, pid, oid, 2, status="case_added", label="fix", draft=CASE)
    await _make_case(app, pid, oid, done)
    r = await c.post(_url(pid, done, "label"), json={"label": "preference"})
    assert (r.json()["label"], r.json()["status"]) == ("preference", "case_added")


async def test_sort_again_sorts_an_unlabelled_item(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    app.state.assistant_model_caller = Judge(FIX)
    iid = await _add(app, pid, oid, 1, agent_feedback_id="fbk_a")
    r = await c.post(_url(pid, iid, "sort"), json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["label"], out["status"]) == ("fix", "case_waiting")
    assert out["draft"]["input"] == "Where is my order?"
    assert agent.statuses["fbk_a"]["status"] == "case_waiting"
    # sorting again replaces the verdict
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "taste"})
    again = (await c.post(_url(pid, iid, "sort"), json={})).json()
    assert (again["label"], again["status"], again["draft"]) == ("preference", "preference", None)
    assert agent.statuses["fbk_a"]["status"] == "preference"


async def test_sort_refusals(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    app.state.assistant_model_caller = Judge(FIX)
    up = await _add(app, pid, oid, 1, rating="up")
    r = await c.post(_url(pid, up, "sort"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, routes.UP_NOT_SORTED)
    made = await _add(app, pid, oid, 2, status="case_added")
    await _make_case(app, pid, oid, made)
    r = await c.post(_url(pid, made, "sort"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, routes.ALREADY_MADE)
    busy = await _add(app, pid, oid, 3)
    sorter._active.add(busy)
    try:
        r = await c.post(_url(pid, busy, "sort"), json={})
        assert (r.status_code, r.json()["detail"]) == (409, routes.SORTING)
    finally:
        sorter._active.discard(busy)


async def test_save_preference_succeeds_and_is_refused(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1)
    r = await c.post(_url(pid, iid, "save-preference"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["statusNote"] == "Saved to their memory."
    assert agent.memories == [("/v1/users/u1/memory", {"text": "Short please."})]
    agent.memory_status = 409
    r = await c.post(_url(pid, iid, "save-preference"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, sync.NO_PREFERENCE)
    own = await _add(app, pid, oid, 2, source="owner", origin="test", agent_feedback_id=None)
    r = await c.post(_url(pid, own, "save-preference"), json={})
    assert (r.status_code, r.json()["detail"]) == (409, sync.NO_PREFERENCE)


async def test_another_owner_gets_404_everywhere(app, fleet):
    _c, oid, pid, _agent = await _setup(app, fleet)
    iid = await _add(app, pid, oid, 1, status="case_waiting", draft=CASE)
    other, _o2 = await _login(app)
    for method, url, body in (
        ("GET", _url(pid), None),
        ("POST", _url(pid, iid, "accept"), {}),
        ("POST", _url(pid, iid, "dismiss"), {}),
        ("POST", _url(pid, iid, "label"), {"label": "fix"}),
        ("POST", _url(pid, iid, "sort"), {}),
        ("POST", _url(pid, iid, "save-preference"), {}),
    ):
        r = (
            await other.request(method, url, json=body)
            if body is not None
            else (await other.request(method, url))
        )
        assert r.status_code == 404, (url, r.status_code)
    assert (await _get(app, iid)).status == "case_waiting"


async def test_an_item_of_another_agent_is_404(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    other = await _project(app, oid, status="ready")
    iid = await _add(app, other, oid, 1)
    assert (await c.post(_url(pid, iid, "dismiss"), json={})).status_code == 404


async def test_write_back_runs_on_every_caller_status_change(app, fleet, monkeypatch):
    c, oid, pid, _agent = await _setup(app, fleet)
    called = []
    real = store.write_back

    async def spy(app_, item_id):
        called.append(item_id)
        return await real(app_, item_id)

    monkeypatch.setattr(store, "write_back", spy)
    iid = await _add(app, pid, oid, 1, draft=CASE)
    await c.post(_url(pid, iid, "label"), json={"label": "fix"})
    await c.post(_url(pid, iid, "accept"), json={})
    await c.post(_url(pid, iid, "dismiss"), json={})
    assert called == [iid, iid, iid]
    own = await _add(app, pid, oid, 2, source="owner", origin="test", agent_feedback_id=None)
    await c.post(_url(pid, own, "dismiss"), json={})
    assert called == [iid, iid, iid]  # an owner's item has no agent to tell


# --- the rulings and carried items --------------------------------------------------------------


@pytest.fixture
def agent_runs(monkeypatch):
    runs = {
        "run_1": {
            "id": "run_1", "created_at": "2026-12-01T10:00:00+00:00", "status": "succeeded",
            "input": "Where is my order?", "output": "Shipped.", "conversation_id": None,
        }
    }  # fmt: skip

    async def session(app, project_id, person_id):
        return activity._Source("test", "c", "k", [])

    async def none(app, pid):
        return None

    async def read(app, src, path, params=None):
        if path == "/v1/runs":
            return 200, {"runs": list(runs.values()), "next_cursor": None}
        return (
            (200, runs[path.rsplit("/", 1)[-1]]) if path.rsplit("/", 1)[-1] in runs else (404, None)
        )

    monkeypatch.setattr(activity, "_test_session", session)
    monkeypatch.setattr(activity, "deployed_source", none)
    monkeypatch.setattr(activity, "_read", read)
    return runs


async def _rate(c, pid, rating="down", origin="test"):
    r = await c.post(
        _url(pid), json={"runId": "run_1", "rating": rating, "from": origin, "correction": "Ask."}
    )
    assert r.status_code == 201, r.text
    await sorter.wait_idle()
    return r


async def test_activity_thumbs_down_waits_but_test_tab_adds(app, agent_runs):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    app.state.assistant_model_caller = Judge(FIX)
    await _rate(c, pid, origin="activity")
    (item,) = (await c.get(_url(pid))).json()["items"]
    assert (item["status"], item["caseId"]) == ("case_waiting", None)
    async with app.state.sessionmaker() as s:
        assert list(await s.scalars(select(SavedCase))) == []
        assert (await s.scalar(select(FeedbackItem))).origin == "activity"
    accepted = (await c.post(_url(pid, item["id"], "accept"), json={})).json()
    assert accepted["status"] == "case_added"
    # the Test tab's thumbs-down still adds by itself
    agent_runs["run_1"]["id"] = "run_2"
    agent_runs["run_2"] = agent_runs.pop("run_1")
    app.state.assistant_model_caller = Judge({**FIX, "case": EDITED})
    r = await c.post(_url(pid), json={"runId": "run_2", "rating": "down", "from": "test"})
    await sorter.wait_idle()
    got = next(i for i in (await c.get(_url(pid))).json()["items"] if i["id"] == r.json()["id"])
    assert got["status"] == "case_added" and got["caseId"]


async def test_rating_up_again_resets_an_unsorted_item(app, agent_runs):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    app.state.assistant_model_caller = Judge(FIX)
    await _rate(c, pid, origin="activity")
    r = await _rate(c, pid, rating="up", origin="activity")
    out = r.json()
    assert (out["rating"], out["label"], out["status"], out["draft"]) == (
        "up", "unlabelled", "received", None,
    )  # fmt: skip
    async with app.state.sessionmaker() as s:
        item = await s.scalar(select(FeedbackItem))
    assert (item.label, item.status, item.draft_ciphertext) == ("unlabelled", "received", None)


async def test_no_second_concurrent_sort_for_one_item(app, fleet):
    _c, oid, pid, _agent = await _setup(app, fleet)
    judge = Judge(FIX, delay=0.1)
    app.state.assistant_model_caller = judge
    iid = await _add(app, pid, oid, 1)
    assert sorter.start(app, iid) is True
    assert sorter.start(app, iid) is False
    assert await sorter.sort_now(app, iid) is False
    await sorter.wait_idle()
    assert len(judge.calls) == 1
    assert sorter.start(app, iid) is True  # free again once done
    await sorter.wait_idle()
    await asyncio.sleep(0)
    assert iid not in sorter._active


# --- a sort never overwrites newer changes ------------------------------------------------------


class Gated:
    """A sorter model that answers `reply` only once `release` is set."""

    def __init__(self, reply) -> None:
        self.reply = reply
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def __call__(self, app, plaintext):
        import json

        from zerolag.assistant.runtime import ModelReply

        async def call(model, system, messages, tools, max_tokens, temperature=None):
            self.started.set()
            await self.release.wait()
            return ModelReply([{"type": "text", "text": json.dumps(self.reply)}], 0)

        return call


async def test_rating_up_during_a_sort_is_not_overwritten(app, agent_runs):
    c, oid = await _login(app)
    pid = await _project(app, oid, status="ready")
    gate = Gated(FIX)
    app.state.assistant_model_caller = gate
    r = await c.post(_url(pid), json={"runId": "run_1", "rating": "down", "from": "test"})
    assert r.status_code == 201
    await asyncio.wait_for(gate.started.wait(), 5)
    up = await c.post(_url(pid), json={"runId": "run_1", "rating": "up", "from": "test"})
    assert up.status_code == 201
    gate.release.set()
    await sorter.wait_idle()
    async with app.state.sessionmaker() as s:
        assert list(await s.scalars(select(SavedCase))) == []
        (item,) = list(await s.scalars(select(FeedbackItem)))
    assert (item.rating, item.label, item.status, item.case_id) == (
        "up", "unlabelled", "received", None,
    )  # fmt: skip
    assert item.draft_ciphertext is None


async def test_dismiss_during_a_sort_stays_dismissed(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    gate = Gated(FIX)
    app.state.assistant_model_caller = gate
    iid = await _add(app, pid, oid, 1, agent_feedback_id="fbk_a")
    assert sorter.start(app, iid)
    await asyncio.wait_for(gate.started.wait(), 5)
    assert sorter.is_sorting(iid)
    r = await c.post(_url(pid, iid, "dismiss"), json={"reason": "No."})
    assert r.json()["status"] == "dismissed"
    gate.release.set()
    await sorter.wait_idle()
    item = await _get(app, iid)
    assert (item.status, item.status_note, item.label) == ("dismissed", "No.", "unlabelled")
    assert item.draft_ciphertext is None and not sorter.is_sorting(iid)


async def test_cursor_survives_the_query_string(app, fleet, monkeypatch):
    c, oid, pid, _agent = await _setup(app, fleet)
    ids = [await _add(app, pid, oid, n) for n in (1, 2, 3)]
    monkeypatch.setattr(routes, "PAGE_MAX", 2)
    first = (await c.get(_url(pid))).json()
    cursor = first["nextCursor"]
    assert all(ch.isalnum() or ch in "._-" for ch in cursor)
    second = (await c.get(_url(pid) + "?cursor=" + cursor)).json()  # no encoding help
    assert [i["id"] for i in first["items"] + second["items"]] == ids[::-1]


async def test_a_pushed_status_write_during_a_sort_keeps_the_verdict(app, fleet):
    _c, oid, pid, _agent = await _setup(app, fleet)
    gate = Gated(FIX)
    app.state.assistant_model_caller = gate
    iid = await _add(app, pid, oid, 1, agent_feedback_id="fbk_a")
    assert sorter.start(app, iid)
    await asyncio.wait_for(gate.started.wait(), 5)
    # the model is answering: no database connection is held for it
    assert app.state.sessionmaker.kw["bind"].pool.checkedout() == 0
    async with app.state.sessionmaker() as s:  # what the write-back does meanwhile
        (await s.get(FeedbackItem, iid)).pushed_status = "received"
        await s.commit()
    gate.release.set()
    await sorter.wait_idle()
    item = await _get(app, iid)
    assert (item.label, item.status) == ("fix", "case_waiting")


async def test_a_dismissed_caller_item_rated_down_again_is_sorted_afresh(app, fleet):
    from test_feedback_sync import _item

    c, _oid, pid, agent = await _setup(app, fleet)
    app.state.assistant_model_caller = Judge(FIX)
    agent.add("fbk_a", 0, rating="up", correction="Ask first.")
    assert await sync.sync_project(app, pid) == 1
    await sorter.wait_idle()
    item = await _item(app, pid, "fbk_a")
    r = await c.post(_url(pid, item.id, "dismiss"), json={"reason": "Fine."})
    assert r.json()["status"] == "dismissed"
    agent.add("fbk_a", 10, rating="down", correction="Ask first.")
    assert await sync.sync_project(app, pid) == 1
    await sorter.wait_idle()
    item = await _item(app, pid, "fbk_a")
    assert (item.rating, item.label, item.status, item.status_note) == (
        "down", "fix", "case_waiting", None,
    )  # fmt: skip
    assert item.draft_ciphertext is not None
    assert agent.statuses["fbk_a"]["status"] == "case_waiting"


async def test_item_json_has_no_raw_user_id_and_list_skips_unreadable(app, fleet):
    c, oid, pid, _agent = await _setup(app, fleet)
    ok = await _add(app, pid, oid, 1)
    await _add(app, pid, oid, 2, content_ciphertext="not sealed at all")
    body = (await c.get(_url(pid))).json()
    assert [i["id"] for i in body["items"]] == [ok] and body["unreadable"] == 1
    assert "userId" not in body["items"][0] and body["items"][0]["hasUser"] is True


async def test_a_sort_again_the_sorter_cannot_answer_restores_the_item(app, fleet):
    c, oid, pid, agent = await _setup(app, fleet)
    app.state.assistant_model_caller = Judge(error=RuntimeError("down"))
    iid = await _add(
        app, pid, oid, 1, agent_feedback_id="fbk_a", label="preference", label_reason="taste",
        status="dismissed", status_note="Not now.", draft=CASE,
    )  # fmt: skip
    r = await c.post(_url(pid, iid, "sort"), json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["label"], out["labelReason"], out["status"]) == ("preference", "taste", "dismissed")
    assert out["statusNote"] == "Not now." and out["draft"] == CASE
    assert agent.statuses == {}  # nothing was written back
