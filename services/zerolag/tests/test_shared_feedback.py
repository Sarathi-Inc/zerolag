"""Level 10 plan 2a, Task 6: feedback from people using a shared AI employee reaches its owner
without their private data, and the owner's Level 8 evidence never reads other people's runs.

Priya owns the AI employee and shares it with her organisation; Rahul and Sam are members.
Rahul's rating keeps only his comment and the step that went wrong: never his request, the
chat, the answer, his app results or the routine. Priya's inbox shows it with a note; Rahul
sees only his own items. No test case can be made from it, and the sorter reads only the
comment.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from test_case_runs import Judge
from test_employee_feedback import _key  # noqa: F401  (fixture: a secret key)
from test_shared_employee_routes import _employee, _join, _person, _share

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantStep, AssistantThread
from zerolag.autonomy import loop
from zerolag.autonomy import watch as watching
from zerolag.autonomy.models import AgentRun, ReleaseWatch
from zerolag.feedback import sorter, store
from zerolag.feedback.models import FeedbackItem

NOTE = "From someone using your shared AI employee. Their messages and app data stay private."
NO_CASE = "This feedback has no conversation to test with."
QUESTION = "Summarise the mail from my bank."
MAIL_BODY = "Your account 4417 is overdrawn by 312 dollars"
ANSWER = "Your bank says the account is overdrawn."
FETCH = ("app_run", {"app": "gmail", "action": "FETCH_EMAILS"}, {"ok": True, "result": MAIL_BODY})
SEND_FAILED = (
    "app_run",
    {"app": "gmail", "action": "SEND_EMAIL", "args": {"to": "boss@bank.test", "body": MAIL_BODY}},
    {"ok": False, "error": f"Gmail refused: {MAIL_BODY}"},
)
FINAL = ("final_answer", {"text": ANSWER}, {"ok": True})
FIX = {
    "label": "fix",
    "reason": "The reply missed the amount.",
    "case": {"checks": [{"kind": "contains", "value": "312"}]},
}


async def _setup(app):
    """Priya's employee shared with her organisation; Rahul and Sam are members."""
    priya_c, priya = await _person(app, "priya@x.io")
    rahul_c, rahul = await _person(app, "rahul@x.io")
    sam_c, sam = await _person(app, "sam@x.io")
    await _join(app, priya, rahul)
    await _join(app, priya, sam)
    employee = await _employee(app, priya)
    await _share(app, priya, employee.project_id)
    return (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee


async def _thread(app, person: str, project_id: str) -> str:
    async with app.state.sessionmaker() as db:
        found = await db.scalar(
            select(AssistantThread.id).where(
                AssistantThread.owner_id == person, AssistantThread.agent_id == project_id
            )
        )
        if found is not None:
            return found
        t = AssistantThread(owner_id=person, title="Inbox helper", agent_id=project_id)
        db.add(t)
        await db.commit()
        return t.id


async def _job(
    app, person: str, project_id: str, steps=(FETCH, SEND_FAILED, FINAL), status="done"
) -> str:
    """A finished job of `person` on the employee, with mail in its app results."""
    settings = app.state.settings
    thread_id = await _thread(app, person, project_id)
    async with app.state.sessionmaker() as db:
        job = AssistantJob(
            thread_id=thread_id,
            owner_id=person,
            agent_id=project_id,
            kind="employee",
            model="m",
            status=status,
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=600,
            input_json=jobs.seal(
                [
                    {"role": "user", "content": "Earlier: my bank is Northwind."},
                    {"role": "assistant", "content": "Noted."},
                    {"role": "user", "content": QUESTION},
                ],
                settings,
            ),
        )
        db.add(job)
        await db.flush()
        for i, (name, data, result) in enumerate(steps, 1):
            db.add(
                AssistantStep(
                    job_id=job.id,
                    seq=i,
                    kind="tool",
                    name=name,
                    tool_use_id=f"tu_{i}",
                    status="done",
                    body_json=jobs.seal({"input": data, "result": result}, settings),
                )
            )
        if status == "done":
            await jobs.post_message(
                db, settings, thread_id, "result", {"text": ANSWER}, job_id=job.id
            )
        await db.commit()
        return job.id


async def _rate(c, pid, run, rating="down", correction="It missed the amount.", origin="chat"):
    body = {"runId": run, "rating": rating, "from": origin}
    if correction is not None:
        body["correction"] = correction
    return await c.post(f"/api/employees/{pid}/feedback", json=body)


async def _items(app, pid) -> list[FeedbackItem]:
    async with app.state.sessionmaker() as s:
        return list(
            await s.scalars(
                select(FeedbackItem)
                .where(FeedbackItem.project_id == pid)
                .order_by(FeedbackItem.created_at)
            )
        )


def _private_bits() -> list[str]:
    """Argument and result values, the request, the chat and the answer: never kept. (The app
    and action names are not private: the step keeps them.)"""
    return [MAIL_BODY, "4417", "boss@bank.test", QUESTION, "Northwind", ANSWER]


# --- the rating -------------------------------------------------------------------------------


async def test_user_rating_stores_no_private_data(app):
    app.state.assistant_model_caller = Judge(FIX)
    (_pc, priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid)
    r = await _rate(rahul_c, pid, job_id)
    assert r.status_code == 201, r.text
    assert set(r.json()["step"]) == {"tool", "app", "action", "status", "error"}
    await sorter.wait_idle()
    (item,) = await _items(app, pid)
    assert (item.source, item.rater_id, item.owner_id) == ("user", rahul, priya)
    assert (item.origin, item.run_id, item.rating) == ("chat", job_id, "down")
    content = store.content_of(item, app.state.settings)
    assert set(content) == {"correction", "step"}
    assert content["correction"] == "It missed the amount."
    step = content["step"]
    assert set(step) == {"tool", "app", "action", "status", "error"}
    # the first failed step, by its names only
    assert (step["tool"], step["app"], step["action"]) == ("app_run", "gmail", "SEND_EMAIL")
    assert step["status"] == "failed"
    assert item.draft_ciphertext is None and item.case_id is None
    # Nothing private anywhere in the row, sealed or not.
    row = {c.name: getattr(item, c.name) for c in FeedbackItem.__table__.columns}
    shown = json.dumps({**row, "content": content}, default=str)
    for bit in _private_bits():
        assert bit not in shown, bit
    # Rahul can't use the owner's route, and a second rating replaces his first.
    r = await rahul_c.post(
        f"/api/projects/{pid}/feedback", json={"runId": job_id, "rating": "up", "from": "chat"}
    )
    assert r.status_code == 404
    r = await _rate(rahul_c, pid, job_id, rating="up", correction=None)
    assert r.status_code == 201, r.text
    (item,) = await _items(app, pid)
    assert item.rating == "up"
    assert store.content_of(item, app.state.settings) == {"correction": None, "step": step}


async def test_user_rating_without_a_failed_step_keeps_the_last(app):
    (_pc, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid, steps=(FETCH, FINAL))
    r = await _rate(rahul_c, pid, job_id, rating="up")
    assert r.status_code == 201, r.text
    assert r.json()["step"] == {
        "tool": "app_run",
        "app": "gmail",
        "action": "FETCH_EMAILS",
        "status": "done",
        "error": None,
    }
    bookkeeping_only = await _job(app, rahul, pid, steps=(FINAL,))
    r = await _rate(rahul_c, pid, bookkeeping_only, rating="up")
    assert r.status_code == 201, r.text
    assert r.json()["step"] is None


async def test_user_rates_only_own_finished_runs(app):
    (priya_c, priya), (rahul_c, rahul), (_sam_c, sam), employee = await _setup(app)
    pid = employee.project_id
    sams = await _job(app, sam, pid)
    priyas = await _job(app, priya, pid)
    running = await _job(app, rahul, pid, status="running")
    assert (await _rate(rahul_c, pid, sams)).status_code == 404
    assert (await _rate(rahul_c, pid, priyas)).status_code == 404
    r = await _rate(rahul_c, pid, running)
    assert (r.status_code, r.json()["detail"]) == (409, "Rate a finished answer.")
    # the owner rates on her own inbox route, never this one
    assert (await _rate(priya_c, pid, priyas)).status_code == 404
    outsider_c, _outsider = await _person(app, "eve@elsewhere.io")
    assert (await _rate(outsider_c, pid, sams)).status_code == 404
    assert (await outsider_c.get(f"/api/employees/{pid}/feedback")).status_code == 404
    assert await _items(app, pid) == []


# --- who sees it ------------------------------------------------------------------------------


async def test_owner_sees_user_feedback_with_note_fields(app):
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    (priya_c, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid)
    assert (await _rate(rahul_c, pid, job_id)).status_code == 201
    await sorter.wait_idle()
    r = await priya_c.get(f"/api/projects/{pid}/feedback")
    assert r.status_code == 200, r.text
    (shown,) = r.json()["items"]
    assert shown["source"] == "user" and shown["note"] == NOTE
    assert shown["correction"] == "It missed the amount."
    assert (shown["step"]["tool"], shown["step"]["status"]) == ("app_run", "failed")
    assert shown["input"] is None and shown["output"] is None and shown["history"] == []
    assert shown["hasUser"] is False and shown["draft"] is None
    text = json.dumps(r.json())
    assert shown["runId"] is None  # the run is Rahul's: never named to the owner
    assert (shown["step"]["app"], shown["step"]["action"]) == ("gmail", "SEND_EMAIL")
    for bit in [*_private_bits(), "rahul", rahul, job_id]:
        assert bit not in text, bit


async def test_user_sees_only_own_feedback(app):
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    (priya_c, priya), (rahul_c, rahul), (sam_c, sam), employee = await _setup(app)
    pid = employee.project_id
    rahuls, sams, priyas = (
        await _job(app, rahul, pid),
        await _job(app, sam, pid),
        await _job(app, priya, pid),
    )
    assert (await _rate(rahul_c, pid, rahuls, correction="Rahul's note.")).status_code == 201
    assert (await _rate(sam_c, pid, sams, correction="Sam's note.")).status_code == 201
    r = await priya_c.post(
        f"/api/projects/{pid}/feedback",
        json={"runId": priyas, "rating": "down", "from": "chat", "correction": "Priya's note."},
    )
    assert r.status_code == 201, r.text
    await sorter.wait_idle()
    r = await rahul_c.get(f"/api/employees/{pid}/feedback")
    assert r.status_code == 200, r.text
    (mine,) = r.json()["items"]
    assert (mine["runId"], mine["correction"]) == (rahuls, "Rahul's note.")
    assert "Sam's" not in r.text and "Priya's" not in r.text
    (sams_view,) = (await sam_c.get(f"/api/employees/{pid}/feedback")).json()["items"]
    assert sams_view["runId"] == sams
    # the owner's inbox lists all three; Rahul still can't read it
    owner_view = (await priya_c.get(f"/api/projects/{pid}/feedback")).json()["items"]
    assert sorted(i["source"] for i in owner_view) == ["owner", "user", "user"]
    assert (await rahul_c.get(f"/api/projects/{pid}/feedback")).status_code == 404
    # the owner's own employee route isn't for her
    assert (await priya_c.get(f"/api/employees/{pid}/feedback")).status_code == 404


async def test_no_case_from_user_feedback_409(app):
    app.state.assistant_model_caller = Judge({"label": "preference", "reason": "Taste."})
    (priya_c, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid)
    assert (await _rate(rahul_c, pid, job_id)).status_code == 201
    await sorter.wait_idle()
    (item,) = await _items(app, pid)
    case = {"input": "Anything", "checks": [{"kind": "contains", "value": "x"}]}
    for body in ({}, {"case": case}):
        r = await priya_c.post(f"/api/projects/{pid}/feedback/{item.id}/accept", json=body)
        assert (r.status_code, r.json()["detail"]) == (409, NO_CASE)
    (item,) = await _items(app, pid)
    assert item.case_id is None and item.draft_ciphertext is None
    # labelled a fix by hand, it still waits for nothing: there's no case to add
    r = await priya_c.post(f"/api/projects/{pid}/feedback/{item.id}/label", json={"label": "fix"})
    assert r.status_code == 200 and r.json()["status"] == "received"
    r = await priya_c.post(f"/api/projects/{pid}/feedback/{item.id}/dismiss", json={})
    assert r.status_code == 200 and r.json()["status"] == "dismissed"


async def test_sorter_handles_user_item(app):
    judge = Judge(FIX)
    app.state.assistant_model_caller = judge
    (_pc, priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid)
    assert (await _rate(rahul_c, pid, job_id)).status_code == 201
    await sorter.wait_idle()
    (item,) = await _items(app, pid)
    assert (item.label, item.status) == ("fix", "received")  # labelled; no case is drafted
    assert item.draft_ciphertext is None and item.case_id is None
    (call,) = judge.calls
    prompt = json.dumps(call["messages"])
    assert "It missed the amount." in prompt
    for bit in _private_bits():
        assert bit not in prompt, bit
    assert call["token"]  # metered under the owner, like any sort
    async with app.state.sessionmaker() as s:
        assert (await s.get(FeedbackItem, item.id)).owner_id == priya


# --- the owner's Level 8 evidence -------------------------------------------------------------


async def test_bad_runs_kept_for_the_owner_are_only_the_owners(app):
    """A rollback or drift keeps bad runs as items for the owner: never another person's run
    (its id or what it was asked), though its numbers still count in the agent's health."""
    (_pc, priya), (_rc, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    hers = await _job(app, priya, pid, status="error")
    his = await _job(app, rahul, pid, status="error")
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as s:
        for run_id in (hers, his):
            s.add(
                AgentRun(
                    project_id=pid,
                    run_id=run_id,
                    version_number=1,
                    created_at=now - timedelta(minutes=5),
                    failed=True,
                )
            )
        w = ReleaseWatch(
            project_id=pid,
            owner_id=priya,
            version_number=1,
            kind="rules",
            stage="watching",
            started_at=now - timedelta(hours=1),
        )
        s.add(w)
        await s.commit()
        assert await watching._bad_runs(s, w) == [hers]
        assert await loop._bad_runs(s, pid, priya, 1, now) == [hers]
        await s.commit()


async def test_shadow_replays_only_the_owners_jobs(app, monkeypatch):
    from test_level8_shadow import Scores, _approve, _candidate_model, _finished, _watch
    from test_level8_shadow import _setup as _shadow_setup

    from zerolag.autonomy import shadow

    monkeypatch.setattr(shadow, "in_use", lambda app: True)
    c, _oid, employee, body = await _shadow_setup(app, monkeypatch)
    pid = employee.project_id
    await _approve(c, pid, body)
    _candidate_model(monkeypatch)
    monkeypatch.setattr(shadow, "score_reply", Scores(live=4, candidate=[4]))
    _rc, rahul = await _person(app, "rahul@x.io")
    his = await _job(app, rahul, pid, steps=(FETCH, FINAL))
    async with app.state.sessionmaker() as s:
        job = await s.get(AssistantJob, his)
        job.version_number = 1
        job.ended_at = datetime.now(UTC) + timedelta(seconds=1)
        await s.commit()
    await _finished(app, employee, 1)
    await watching.advance(app, pid, datetime.now(UTC))
    w = await _watch(app, pid)
    assert w.stage == "shadow"
    assert his not in [e["jobId"] for e in w.state["shadow"]]
    assert his not in (w.state.get("skipped") or [])
    assert len(w.state["shadow"]) == 1
    await c.aclose()


async def test_rerating_a_run_sorts_it_once(app):
    """Each thumbs-down on the same run would cost the owner a sort: a user's item is sorted
    the first time only; later ratings update it without sorting again."""
    judge = Judge({"label": "preference", "reason": "Taste."})
    app.state.assistant_model_caller = judge
    (_pc, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    job_id = await _job(app, rahul, pid)
    for comment in ("First.", "First.", "Changed my mind.", "Changed my mind."):
        r = await _rate(rahul_c, pid, job_id, correction=comment)
        assert r.status_code == 201, r.text
        await sorter.wait_idle()
    assert len(judge.calls) == 1
    (item,) = await _items(app, pid)
    assert store.content_of(item, app.state.settings)["correction"] == "Changed my mind."
    assert item.label == "preference"


async def test_a_null_error_is_not_a_failed_step(app):
    (_pc, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    fine = ("app_run", {"app": "gmail", "action": "FETCH_EMAILS"}, {"ok": True, "error": None})
    job_id = await _job(app, rahul, pid, steps=(fine, FETCH, FINAL))
    r = await _rate(rahul_c, pid, job_id, rating="up")
    assert r.status_code == 201, r.text
    assert r.json()["step"]["status"] == "done"


async def test_only_an_app_call_step_keeps_app_and_action_names(app):
    """Another tool's `app`/`action` inputs are its own data, not an app call's names."""
    (_pc, _priya), (rahul_c, rahul), _sam, employee = await _setup(app)
    pid = employee.project_id
    other = ("web_search", {"app": "Northwind", "action": "overdrawn"}, {"ok": True})
    job_id = await _job(app, rahul, pid, steps=(FETCH, other, FINAL))
    r = await _rate(rahul_c, pid, job_id, rating="up")
    assert r.status_code == 201, r.text
    assert r.json()["step"] == {
        "tool": "web_search",
        "app": None,
        "action": None,
        "status": "done",
        "error": None,
    }
